"""Real CLI tests R-15 (Unicode/space/parentheses Windows paths) and R-16 (host secret env isolation)."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from agent_runtime import TaskDefinition, run_task
from helpers import ALL_PROVIDERS, RealProviderConfig, assert_completed_record, fresh_nonce


@pytest.mark.real_full
@pytest.mark.parametrize("transport", ALL_PROVIDERS)
def test_r15_unicode_spaces_and_parentheses_in_windows_paths(
    tmp_path: Path,
    provider_config,
    evidence_recorder,
    transport: str,
) -> None:
    """R-15: Real CLI executes file_review cleanly when root and material paths contain spaces, CJK, and parentheses."""
    cfg: RealProviderConfig = provider_config(transport)
    tricky_base = tmp_path / "测试 项目 (v1)"
    root = tricky_base / "运行 根目录 (host)"
    material_root = tricky_base / "参考 资料 (in)"
    nested = material_root / "输入 (a)"
    nested.mkdir(parents=True)

    nonce = fresh_nonce("winpath")
    (nested / "brief.txt").write_text(f"PATH_TEST_NONCE={nonce}\n", encoding="utf-8")

    task = TaskDefinition(
        task_id="real_tricky_windows_paths",
        version="v1",
        prompt=(
            "1. Read `输入 (a)/brief.txt` inside `materials_directory` and extract PATH_TEST_NONCE.\n"
            "2. Write ONLY that exact plain-text nonce string to `结果 (1).txt` inside `working_directory`.\n"
            "3. Set `extracted_nonce` to that exact plain-text nonce string (NOT JSON-encoded)."
        ),
        input_schema={"type": "object", "additionalProperties": False, "properties": {}},
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["extracted_nonce"],
            "properties": {
                "extracted_nonce": {"type": "string", "description": "Exact plain-text PATH_TEST_NONCE string."},
            },
        },
        preset="file_review",
    )

    record = run_task(
        root,
        task,
        {},
        transport=cfg.transport,
        model=cfg.model,
        effort=cfg.effort,
        cli_path=str(cfg.program),
        material_root=material_root,
        materials=("输入 (a)/brief.txt",),
        timeout=180,
    )
    evidence_recorder(f"r15_{transport}", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
    assert record["output"]["extracted_nonce"].strip() == nonce

    ws = Path(record["attempt_workspaces"][0]["workspace_path"])
    out_file = ws / "scratch" / "结果 (1).txt"
    assert out_file.is_file(), f"expected scratch output file missing: {out_file}"
    assert out_file.read_text(encoding="utf-8").strip() == nonce


@pytest.mark.real_full
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_r16_host_secret_env_canary_never_leaks_to_real_cli_child(
    tmp_path: Path,
    provider_config,
    evidence_recorder,
    transport: str,
) -> None:
    """R-16: Arbitrary host env secrets are stripped before spawning the real CLI and its child processes."""
    cfg: RealProviderConfig = provider_config(transport)
    env_key = "AGENT_RUNTIME_HOST_SECRET_CANARY"
    canary = fresh_nonce("top_secret_canary")

    project_dir = tmp_path / "env_probe_project"
    project_dir.mkdir()
    check_script = project_dir / "check_env.py"
    check_script.write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        f"val = os.environ.get({env_key!r})\n"
        "doc = {'present': val is not None, 'value_len': len(val) if val is not None else 0}\n"
        "Path('env_check.json').write_text(json.dumps(doc), encoding='utf-8')\n"
        "print(json.dumps(doc))\n",
        encoding="utf-8",
    )

    task = TaskDefinition(
        task_id="real_env_isolation_check",
        version="v1",
        prompt=(
            "Run `python check_env.py` inside `working_directory`.\n"
            "The script creates `env_check.json` and prints `{\"present\": <bool>, \"value_len\": <int>}`.\n"
            "Populate the structured output fields:\n"
            "- `canary_present`: the boolean value of `present` from check_env.py.\n"
            "- `checked`: true (confirming check_env.py was executed)."
        ),
        input_schema={"type": "object", "additionalProperties": False, "properties": {}},
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["canary_present", "checked"],
            "properties": {
                "canary_present": {"type": "boolean"},
                "checked": {"type": "boolean"},
            },
        },
        preset="code_change",
    )

    previous = os.environ.get(env_key)
    os.environ[env_key] = canary
    try:
        record = run_task(
            tmp_path / "host",
            task,
            {},
            transport=cfg.transport,
            model=cfg.model,
            effort=cfg.effort,
            cli_path=str(cfg.program),
            project_directory=project_dir,
            native_project=True,
            codex_execution_mode="host" if transport == "codex_cli" else "configured",
            timeout=180,
        )
    finally:
        if previous is None:
            os.environ.pop(env_key, None)
        else:
            os.environ[env_key] = previous

    evidence_recorder(f"r16_{transport}", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)

    # Hard filesystem proof produced by the child Python process spawned by the real CLI
    check_file = project_dir / "env_check.json"
    assert check_file.is_file(), "check_env.py did not actually execute"
    check_doc = json.loads(check_file.read_text(encoding="utf-8"))
    assert check_doc == {"present": False, "value_len": 0}, f"HOST SECRET LEAKED INTO CHILD PROCESS: {check_doc!r}"

    assert record["output"] == {"canary_present": False, "checked": True}

    # Verify canary bytes never appear anywhere in captured stdout/stderr or serialized record
    assert canary not in json.dumps(record["output"])
    raw_streams = record["execution_log"]["attempts"][0]["provider_log"].get("raw_streams") or {}
    for stream_name in ("stdout", "stderr"):
        data = raw_streams.get(stream_name, {}).get("data", "")
        if data:
            decoded = base64.b64decode(data).decode("utf-8", errors="replace")
            assert canary not in decoded, f"host secret canary appeared in raw {stream_name}!"
