"""Real CLI tests R-08 through R-12: timeout kill, active cancel, idempotency, fast-exit diagnostics, complex schemas."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import threading
import time

import pytest

from agent_runtime import TaskDefinition, inspect_test_run_record, run_task
from agent_runtime.definitions import json_bytes
from helpers import (
    ALL_PROVIDERS,
    RealProviderConfig,
    assert_completed_record,
    configure_local_mcp,
    force_kill_pid,
    fresh_nonce,
    is_pid_alive,
    process_creation_time,
    require_mcp_package,
    write_slow_mcp_server,
)


@pytest.mark.real_full
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_r08_real_timeout_terminates_cli_and_child_process_tree(
    tmp_path: Path,
    provider_config,
    evidence_recorder,
    transport: str,
) -> None:
    """R-08: Real timeout triggers Windows Job Object termination across CLI -> MCP child -> grandchild."""
    require_mcp_package()
    cfg: RealProviderConfig = provider_config(transport)
    root = tmp_path / "host"
    project_dir = tmp_path / "project"
    project_dir.mkdir()

    slow_script = write_slow_mcp_server(tmp_path / "slow_mcp_server.py")
    pids_file = tmp_path / "slow_tree_pids.json"

    server_spec: dict = {
        "script": slow_script,
        "args": ["--pids-file", str(pids_file), "--sleep-seconds", "180"],
    }
    if transport == "codex_cli":
        server_spec["extra_config"] = {"tool_timeout_sec": 120}

    configure_local_mcp(
        root,
        transport=cfg.transport,
        servers={"slow_tree": server_spec},
    )

    observed_pids: dict[int, int | None] = {}

    def observer(snapshot) -> None:
        if snapshot.process_id and snapshot.process_id not in observed_pids:
            observed_pids[snapshot.process_id] = process_creation_time(snapshot.process_id)

    task = TaskDefinition(
        task_id="real_timeout_tree",
        version="v1",
        prompt=(
            "Immediately call the `slow_wait` tool from the `slow_tree` MCP server and wait for it to return. "
            "Then populate `status` with the returned status string."
        ),
        input_schema={"type": "object", "additionalProperties": False, "properties": {}},
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["status"],
            "properties": {"status": {"type": "string"}},
        },
        preset="mcp_data",
        mcp_connections=("slow_tree",),
    )

    try:
        record = run_task(
            root,
            task,
            {},
            transport=cfg.transport,
            model=cfg.model,
            effort=cfg.effort,
            cli_path=str(cfg.program),
            project_directory=project_dir,
            native_project=False,
            progress_observer=observer,
            timeout=25,
        )
        evidence_recorder(f"r08_{transport}", record)

        assert record["status"] == "failed", f"expected timeout failure, got: {record.get('status')} / {record.get('output')}"
        assert record["failure_detail"] is not None
        assert record["failure_detail"]["error_type"] in {"CliProcessTimeout", "TimeoutExpired"}, record["failure_detail"]
        assert record["failure_detail"]["stop_reason"] == "timeout", record["failure_detail"]
        assert record["process"]["stop_confirmed"] is True, record["process"]
        assert record["process"]["cleanup_error"] is None, record["process"]
        assert record["attempt_workspaces"][0]["sealed"] is True

        # Give OS a tiny moment to finalize exit status visibility after Job termination
        time.sleep(0.2)
        for pid, created in observed_pids.items():
            assert not is_pid_alive(pid, created_at=created), f"real CLI process {pid} survived timeout termination!"

        tree_pids = json.loads(pids_file.read_text(encoding="utf-8")) if pids_file.is_file() else {}
        if not tree_pids.get("grandchild_pid"):
            pytest.skip("unverified: timeout occurred before slow_wait spawned a grandchild")
        for label in ("server_pid", "grandchild_pid"):
            pid = tree_pids[label]
            created = tree_pids.get(label.replace("_pid", "_created"))
            assert not is_pid_alive(pid, created_at=created), f"descendant process {label}={pid} survived Job Object kill!"
    finally:
        # Safety net: if a regression left a sleeper running, kill it so the host stays clean
        for pid, created in observed_pids.items():
            force_kill_pid(pid, created_at=created)
        if pids_file.is_file():
            try:
                tree_pids = json.loads(pids_file.read_text(encoding="utf-8"))
                for label in ("grandchild_pid", "server_pid"):
                    pid = tree_pids.get(label)
                    if isinstance(pid, int):
                        force_kill_pid(pid, created_at=tree_pids.get(label.replace("_pid", "_created")))
            except (OSError, ValueError):
                pass


@pytest.mark.real_full
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_r09_real_active_cancellation_and_progress_channel(
    tmp_path: Path,
    provider_config,
    evidence_recorder,
    transport: str,
) -> None:
    """R-09: Real in-flight CLI is cancelled via cancel_requested triggered from live progress_observer."""
    cfg: RealProviderConfig = provider_config(transport)
    cancel_event = threading.Event()
    finished_event = threading.Event()
    lock = threading.Lock()
    triggers: list[str] = []
    observed_pids: dict[int, int | None] = {}
    timers: list[threading.Timer] = []

    def observer(snapshot) -> None:
        with lock:
            triggers.append(snapshot.update_trigger)
            if snapshot.process_id and snapshot.process_id not in observed_pids:
                observed_pids[snapshot.process_id] = process_creation_time(snapshot.process_id)
            if snapshot.update_trigger == "process_started" and not timers:
                timer = threading.Timer(0.35, cancel_event.set)
                timer.daemon = True
                timers.append(timer)
                timer.start()
            if snapshot.update_trigger == "process_finished":
                finished_event.set()

    task = TaskDefinition(
        task_id="real_cancel_midflight",
        version="v1",
        prompt=(
            "Write a comprehensive 20-entry architectural review catalog comparing distributed storage engines, "
            "providing a detailed paragraph for every single entry."
        ),
        input_schema={"type": "object", "additionalProperties": False, "properties": {}},
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["entries"],
            "properties": {
                "entries": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["name", "analysis"],
                        "properties": {
                            "name": {"type": "string"},
                            "analysis": {"type": "string"},
                        },
                    },
                },
            },
        },
        preset="structured_output",
    )

    try:
        record = run_task(
            tmp_path / "host",
            task,
            {},
            transport=cfg.transport,
            model=cfg.model,
            effort=cfg.effort,
            cli_path=str(cfg.program),
            cancel_requested=cancel_event.is_set,
            progress_observer=observer,
            timeout=120,
        )
    finally:
        for timer in timers:
            timer.cancel()

    evidence_recorder(f"r09_{transport}", record)
    finished_event.wait(timeout=1.5)

    assert record["status"] == "cancelled", f"expected cancelled, got {record.get('status')}: {record.get('failure_detail')}"
    assert record["process"]["stop_confirmed"] is True, record["process"]
    assert record["process"]["cleanup_error"] is None, record["process"]
    assert record["attempt_workspaces"][0]["sealed"] is True

    with lock:
        seen_triggers = list(triggers)
        seen_pids = dict(observed_pids)
    assert "process_started" in seen_triggers, seen_triggers
    assert "process_finished" in seen_triggers, seen_triggers

    time.sleep(0.2)
    for pid, created in seen_pids.items():
        assert not is_pid_alive(pid, created_at=created), f"cancelled CLI process {pid} is still running"


@pytest.mark.real_smoke
def test_r10_request_id_real_replay_conflict_and_unknown_outcome_guard(
    tmp_path: Path,
    any_primary_provider: RealProviderConfig,
    evidence_recorder,
) -> None:
    """R-10: Real run replays durably across wall-clock advance, rejects changed input, and blocks unknown outcome."""
    cfg = any_primary_provider
    root = tmp_path / "host"
    req_id = fresh_nonce("idemp")
    nonce = fresh_nonce("val")

    task = TaskDefinition(
        task_id="real_idempotency_check",
        version="v1",
        prompt="Copy input.nonce verbatim into `echo_nonce` (plain string only, NOT JSON-encoded).",
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["nonce"],
            "properties": {"nonce": {"type": "string"}},
        },
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["echo_nonce"],
            "properties": {
                "echo_nonce": {"type": "string", "description": "Exact plain-text copy of input.nonce."},
            },
        },
        preset="structured_output",
    )

    common_kwargs = dict(
        transport=cfg.transport,
        model=cfg.model,
        effort=cfg.effort,
        cli_path=str(cfg.program),
        request_id=req_id,
        timeout=120,
    )

    first = run_task(root, task, {"nonce": nonce}, **common_kwargs)
    evidence_recorder(f"r10_{cfg.transport}", first)
    assert_completed_record(first, transport=cfg.transport, requested_model=cfg.model)
    assert first["output"] == {"echo_nonce": nonce}

    # Advance real wall clock > 1s to verify timestamp never pollutes request identity
    time.sleep(1.1)
    t0 = time.monotonic()
    replayed = run_task(root, task, {"nonce": nonce}, **common_kwargs)
    replay_elapsed = time.monotonic() - t0
    assert replayed == first
    assert replay_elapsed < 1.0, f"replay took {replay_elapsed:.2f}s; expected instant durable replay without re-running CLI"

    # Reusing the same request_id with changed input must fail immediately
    with pytest.raises(ValueError, match="different task"):
        run_task(root, task, {"nonce": fresh_nonce("other")}, **common_kwargs)

    # Simulate an interrupted/uncertain invocation still marked 'running' on disk
    record_path = Path(first["record_path"])
    mutated = dict(first)
    mutated["status"] = "running"
    record_path.write_bytes(json_bytes(mutated))
    with pytest.raises(RuntimeError, match="unknown outcome"):
        run_task(root, task, {"nonce": nonce}, **common_kwargs)


@pytest.mark.real_full
@pytest.mark.parametrize("transport", ALL_PROVIDERS)
def test_r11_real_invalid_model_fast_exit_preserves_diagnostics(
    tmp_path: Path,
    provider_config,
    evidence_recorder,
    transport: str,
) -> None:
    """R-11: Real fast-exit error (invalid model) keeps diagnostics and is not misclassified as startup failure."""
    cfg: RealProviderConfig = provider_config(transport)
    task = TaskDefinition(
        task_id="real_invalid_model",
        version="v1",
        prompt="Return ok.",
        input_schema={"type": "object", "additionalProperties": False, "properties": {}},
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["ok"],
            "properties": {"ok": {"type": "string"}},
        },
        preset="structured_output",
    )

    record = run_task(
        tmp_path / "host",
        task,
        {},
        transport=cfg.transport,
        model="nonexistent-model-real-test-xyz-999",
        effort=cfg.effort,
        cli_path=str(cfg.program),
        timeout=60,
    )
    evidence_recorder(f"r11_{transport}", record)

    assert record["status"] == "failed", f"expected failure for bogus model, got: {record}"
    assert record["failure_detail"] is not None
    assert record["failure_detail"]["error_type"] != "CliProcessStartupError", (
        f"fast-exit error was misclassified as startup error: {record['failure_detail']}"
    )
    if record["failure_detail"]["error_type"] in {"CliProcessTimeout", "TimeoutExpired"}:
        pytest.skip("unverified: invalid-model call reached the deadline instead of exiting quickly")
    assert record["process"]["stop_confirmed"] is True, record["process"]
    assert record["process"]["cleanup_error"] is None, record["process"]

    provider_log = record["execution_log"]["attempts"][0]["provider_log"]
    raw_streams = provider_log.get("raw_streams") or {}
    stdout_bytes = base64.b64decode(raw_streams.get("stdout", {}).get("data", "")) if "stdout" in raw_streams else b""
    stderr_bytes = base64.b64decode(raw_streams.get("stderr", {}).get("data", "")) if "stderr" in raw_streams else b""
    assert len(stdout_bytes) + len(stderr_bytes) > 0, f"fast-exit diagnostics lost: {provider_log}"

    inspected = inspect_test_run_record(record["record_path"], view="log")
    assert inspected["outcome"] == "failed"
    assert inspected["execution_log"]["attempts"]


@pytest.mark.real_full
@pytest.mark.parametrize("transport", ALL_PROVIDERS)
def test_r12_complex_schema_projection_optional_and_nullable_fields(
    tmp_path: Path,
    provider_config,
    evidence_recorder,
    transport: str,
) -> None:
    """R-12: Complex schema (enum, nested object, array, omitted optional field, required null) across all 3 CLIs."""
    cfg: RealProviderConfig = provider_config(transport)
    nonce = fresh_nonce("schema")

    task = TaskDefinition(
        task_id="real_complex_schema",
        version="v1",
        prompt=(
            "Populate the structured output using these exact rules:\n"
            "- `verdict`: must be `approved`.\n"
            "- `meta`: `{\"nonce\": input.nonce, \"item_count\": 2}`.\n"
            "- `items`: exactly 2 items in order: `{\"code\": \"ALPHA\", \"score\": 10}` and `{\"code\": \"BETA\", \"score\": 20}`.\n"
            "- `nullable_reason`: must be `null` (JSON null, NOT the string \"null\").\n"
            "- `optional_comment`: OMIT this optional field (or set it to `null` if your schema requires every key)."
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["nonce"],
            "properties": {"nonce": {"type": "string"}},
        },
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["verdict", "meta", "items", "nullable_reason"],
            "properties": {
                "verdict": {
                    "type": "string",
                    "enum": ["approved", "rejected", "needs_review"],
                    "description": "Must be 'approved'.",
                },
                "meta": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["nonce", "item_count"],
                    "properties": {
                        "nonce": {"type": "string", "description": "Exact plain-text input.nonce."},
                        "item_count": {"type": "integer", "description": "Number of items (2)."},
                    },
                },
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["code", "score"],
                        "properties": {
                            "code": {"type": "string"},
                            "score": {"type": "integer"},
                        },
                    },
                },
                "nullable_reason": {
                    "anyOf": [{"type": "string"}, {"type": "null"}],
                    "description": "Must be JSON null.",
                },
                "optional_comment": {
                    "type": "string",
                    "description": "Optional field; omit it (or pass null if required by strict schema).",
                },
            },
        },
        preset="structured_output",
    )

    record = run_task(
        tmp_path / "host",
        task,
        {"nonce": nonce},
        transport=cfg.transport,
        model=cfg.model,
        effort=cfg.effort,
        cli_path=str(cfg.program),
        timeout=120,
    )
    evidence_recorder(f"r12_{transport}", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)

    out = record["output"]
    assert out["verdict"] == "approved"
    assert out["meta"] == {"nonce": nonce, "item_count": 2}
    assert out["items"] == [{"code": "ALPHA", "score": 10}, {"code": "BETA", "score": 20}]
    assert "nullable_reason" in out and out["nullable_reason"] is None
    assert "optional_comment" not in out, (
        f"optional_comment should be omitted after canonical normalization: {out!r}"
    )
