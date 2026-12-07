"""Execute one versioned task, record observed facts, and never replay unknown effects."""
from __future__ import annotations
from contextlib import ExitStack
import json
import os
import platform
from pathlib import Path
import subprocess
import sys
import time
import uuid

from . import __version__
from .definitions import TaskDefinition, atomic_write, digest, exclusive_file, json_bytes, ordinary_path, read_json, safe_name
from .foundation.foundation_environment_setup import setup_runtime
from .invocation.invocation_cli_logging import captured_cli_streams
from .invocation.invocation_host_platform_selection import HOST_PLATFORM, private_temporary_directory, merge_environment
from .invocation.invocation_process_execution import (
    run_cli_process, CliProcessInterrupted, CliProgressChannel, CliProcessStartupError, CliProcessError,
)
from .invocation.invocation_workspace_preparation import (
    prepare_attempt_workspace, lease_attempt_workspace, _seal_attempt_workspace_locked, utc_now_instant,
    AttemptWorkspaceConflictError,
)
from .providers import parse_response, prepare_call, configuration_for_call
from .launch import launch_expectation, capture_launch, LaunchConfigurationMismatch
from .call_inputs import execution_options, prepare_inputs, resolve_startup


def run_task(root: Path, task: TaskDefinition, input_payload: dict, *, transport=None, model=None, effort=None,
             timeout=None, cli_path=None, project_directory=None, native_project=False,
             codex_execution_mode=None, command_permits=(), material_root=None, materials=(),
             read_only_dependencies=(), request_id=None, cancel_requested=None, progress_observer=None,
             deliverables=(), context_refs=None, max_deliverable_bytes=64 * 1024 * 1024,
             max_deliverable_total_bytes=256 * 1024 * 1024,
             agent_environment=None, process_runner=run_cli_process) -> dict:
    """Execute one versioned task once and return a durable ``runtime_run_record_v1`` dict.

    Holds one continuous Attempt workspace lease from before the initial
    ``running`` record is written through deliverable capture (after confirmed
    stop), workspace sealing, and final dual-snapshot publication. All presets
    default to no OS sandbox; the provider owns its tools, login, and service
    authorization.

    Args:
        root: Project root holding ``.runtime/config.json``, ``.runtime/runs/``,
            and ``.runtime/requests/``.
        task: Validated ``TaskDefinition`` to execute.
        input_payload: JSON object validated against ``task.input_schema``.
        transport: Provider transport (``claude_cli``, ``codex_cli``, or
            ``antigravity_cli``); falls back to ``execution_options``.
        model: Explicit provider model ID.
        effort: Explicit reasoning effort profile.
        timeout: Wall-clock budget in seconds (``1..86400``).
        cli_path: Optional override path to the native ``.exe`` executable.
        project_directory: Caller-owned project directory (required for
            ``code_change`` / ``mcp_data``; never deleted or cleaned by Runtime).
        native_project: When True, allow the project's own instructions/Skills.
        codex_execution_mode: ``"host"`` (default, no OS sandbox) or explicit
            opt-in ``"configured"``.
        command_permits: Repeatable provider-native command rules (Claude /
            Antigravity only; unsupported by Codex).
        material_root: Source directory for read-only material files.
        materials: Relative material paths under ``material_root``, or None for all.
        read_only_dependencies: Extra read-only directory paths for file/project tasks.
        request_id: Optional idempotency key. Reusing an identical request returns
            the saved terminal stop-confirmed record without re-invoking the CLI;
            differing inputs/options raise ``ValueError``; running or stop-uncertain
            records raise ``RuntimeError`` and are never auto-retried.
        cancel_requested: Optional zero-arg callable polled for active cancellation.
        progress_observer: Optional callback receiving ``CliProgressChannel`` snapshots.
        deliverables: Declared project-relative file paths copied read-only into
            ``attempt/deliverables/`` after confirmed process stop and before sealing.
        context_refs: Optional flat map of caller-declared non-secret JSON scalars.
        max_deliverable_bytes: Per-file byte cap for deliverable snapshots (default 64 MiB).
        max_deliverable_total_bytes: Aggregate attempted-copy byte cap (default 256 MiB).
        process_runner: Internal/test seam; defaults to native ``run_cli_process``.

    Returns:
        Saved ``runtime_run_record_v1`` dictionary containing ``run_id``,
        ``status``, ``lease_scope``, ``output`` / ``failure_detail``,
        ``usage`` (``normalized_tokens_v1``), ``execution_host``,
        ``context_refs``, ``process``, ``execution_log``, ``attempt_workspaces``,
        and (when declared) ``deliverables`` / ``deliverable_limits``.
    """
    from jsonschema import Draft202012Validator
    from .deliverables import capture_deliverables
    budget_start = time.monotonic()
    prepared = prepare_inputs(root, task, input_payload, transport=transport, model=model, effort=effort, timeout=timeout,
        cli_path=cli_path, project_directory=project_directory, native_project=native_project,
        codex_execution_mode=codex_execution_mode, command_permits=command_permits, material_root=material_root,
        materials=materials, read_only_dependencies=read_only_dependencies, request_id=request_id, deliverables=deliverables,
        context_refs=context_refs, max_deliverable_bytes=max_deliverable_bytes,
        max_deliverable_total_bytes=max_deliverable_total_bytes, agent_environment=agent_environment)
    root, task, input_bytes = prepared["root"], prepared["task"], prepared["input_bytes"]
    options, parameter_sources = prepared["options"], prepared["sources"]
    transport, codex_execution_mode = options["transport_kind"], prepared["mode"]
    workspace_root, project = prepared["workspace_root"], prepared["project"]
    material_rows, dependencies = prepared["material_rows"], prepared["dependencies"]
    declared, context, command_permits = prepared["declared"], prepared["context"], prepared["permits"]
    deadline = budget_start + options["run_timeout_seconds"]
    requested = safe_name(request_id, "request_id") if request_id is not None else "request_" + uuid.uuid4().hex
    request_path = root / ".runtime" / "requests" / (requested + ".json")
    identity = {"definition_sha256": task.sha256, "input_sha256": digest(input_bytes), "options": options,
                "project_directory": str(project) if project else None, "native_project": native_project,
                "codex_execution_mode": codex_execution_mode, "command_permits": list(command_permits),
                "material_files": [("/".join(parts), digest(body)) for parts, body, _ in material_rows],
                "read_only_dependencies": list(map(str, dependencies)), "cli_path": str(cli_path) if cli_path else None}
    if prepared["agent_environment"]:
        identity["agent_environment_sha256"] = digest(json_bytes(prepared["agent_environment"]))
    if context:
        identity["context_refs"] = context
    if declared:
        identity.update(deliverables=list(declared), deliverable_limits={"per_file_bytes": max_deliverable_bytes,
                                                                       "total_bytes": max_deliverable_total_bytes})
    # JSON roundtrip makes repeated requests compare exactly after disk readback.
    identity = json.loads(json_bytes(identity))
    with exclusive_file(request_path.with_suffix(".lock"), busy_message=f"request_id {requested!r} is already in use"):
        if os.path.lexists(request_path):
            previous = read_json(ordinary_path(request_path, root=root))
            if previous["request"] != identity:
                raise ValueError("request_id was already used with different task inputs or configuration")
            record = read_json(ordinary_path(previous["record_path"], root=root / ".runtime" / "runs"))
            if record.get("request_id") != requested or record.get("definition_sha256") != task.sha256:
                raise ValueError("saved record belongs to a different request or task definition")
            if record["status"] == "running" or not record.get("process", {}).get("stop_confirmed", False):
                raise RuntimeError("previous invocation has an unknown outcome; inspect its record before an explicit new request")
            return record
        run_id = "run_" + uuid.uuid4().hex
        attempt_id = "attempt_" + uuid.uuid4().hex
        startup = resolve_startup(prepared, cwd=project or workspace_root / attempt_id / "scratch")
        setup_runtime(root)
        run_path = root / ".runtime" / "runs" / run_id / "record.json"
        attempt = prepare_attempt_workspace(workspace_root=workspace_root,
                    attempt_identity={"attempt_id": attempt_id, "run_id": run_id, "task_id": task.task_id})
        archive_path = attempt / "archive" / "execution_record.json"
        record = {"schema_version": "runtime_run_record_v1", "run_id": run_id, "task_id": task.task_id,
                  "task_version": task.version, "definition_sha256": task.sha256, "input_sha256": identity["input_sha256"], "request_id": requested,
                  "status": "running", "persistence": "local", "lease_scope": "record_lifetime", "started_at_utc": utc_now_instant(),
                  "model": options["model_id"], "effort": options["reasoning_profile"], "transport": transport,
                  "run_timeout_seconds": options["run_timeout_seconds"], "execution_parameter_sources": parameter_sources,
                  "runtime_version": __version__, "attempt_id": attempt_id, "record_path": str(run_path),
                  "execution_host": {"python_executable": sys.executable, "python_version": platform.python_version(),
                                     "os_platform": platform.platform(), "machine": platform.machine()},
                  "context_refs": context, "environment_selection": startup["environment_selection"],
                  "process": {"stop_confirmed": False}, "output": None, "failure_detail": None,
                  "attempt_workspaces": [{"attempt_id": attempt_id, "workspace_path": str(attempt), "archive_path": str(archive_path), "sealed": False,
                                           "project_directory": str(project) if project else None}]}
        if declared:
            record["deliverables"] = [{"declared_path": name, "status": "pending"} for name in declared]
            record["deliverable_limits"] = identity["deliverable_limits"]
        with lease_attempt_workspace(attempt):
            atomic_write(run_path, json_bytes(record))
            atomic_write(request_path, json_bytes({"request": identity, "record_path": str(run_path)}))
            log = {"transport": transport, "stop_confirmed": True}
            outcome = None
            def owned_process(**kwargs):
                try:
                    return process_runner(**kwargs)
                except BaseException as exc:
                    if hasattr(exc, "stdout_bytes"):
                        log.update(captured_cli_streams(exc))
                    known = isinstance(exc, (CliProcessStartupError, CliProcessError, subprocess.TimeoutExpired, CliProcessInterrupted))
                    log["stop_confirmed"] = known and getattr(exc, "cleanup_error", None) is None
                    log["cleanup_error"] = getattr(exc, "cleanup_error", None)
                    log["exit_code"] = getattr(exc, "returncode", None)
                    log["stop_reason"] = getattr(exc, "stop_reason", None)
                    if isinstance(exc, (KeyboardInterrupt, CliProcessInterrupted)):
                        record["status"] = "cancelled"
                    raise
            try:
                with ExitStack() as resources:
                    temporary = resources.enter_context(private_temporary_directory(prefix="runtime_cli_", clear_read_only=True,
                                                      retain=lambda: not log["stop_confirmed"]))
                    control = resources.enter_context(private_temporary_directory(prefix="runtime_control_",
                                                      retain=lambda: not log["stop_confirmed"]))
                    scratch, material_dir = attempt / "scratch", attempt / "materials"
                    HOST_PLATFORM.create_task_directory(scratch)
                    HOST_PLATFORM.write_material_tree(material_dir, material_rows)
                    before_materials = HOST_PLATFORM.material_tree_state(material_dir)
                    cwd = project or scratch
                    connections = startup["connections"]
                    environment = merge_environment(startup["environment"], {"TEMP": str(temporary), "TMP": str(temporary),
                        "TMPDIR": str(temporary), "CLAUDE_CODE_TMPDIR": str(temporary)})
                    program = startup["program"]
                    def probe(argv, *, private=False):
                        try:
                            result = owned_process(argv=argv, prompt="", cwd=cwd, timeout_seconds=min(30, options["run_timeout_seconds"]),
                                environment=environment, deadline_monotonic=deadline, user_cancel_requested=cancel_requested,
                                max_output_bytes=1 << 20, contain_process_tree=True)
                        except BaseException:
                            if private:
                                log.pop("raw_streams", None)
                            raise
                        if result.returncode:
                            if private:
                                raise OSError(f"Codex MCP inventory failed (exit {result.returncode})")
                            log.update(captured_cli_streams(result), exit_code=result.returncode)
                            raise subprocess.CalledProcessError(result.returncode, argv, output=result.stdout, stderr=result.stderr)
                        return result
                    version = probe([str(program), "--version"])
                    log["cli_version"] = version.stdout.strip()
                    disabled = []
                    locations = {"working_directory": str(cwd), "materials_directory": str(material_dir),
                                 "writable_directories": [str(cwd)] if task.preset != "structured_output" else [],
                                 "read_only_dependencies": list(map(str, dependencies)), "runtime_python": sys.executable}
                    prompt = task.prompt + "\n\n## Task input\n" + input_bytes.decode()
                    if task.preset != "structured_output":
                        prompt = "## Runtime Invocation Locations\n" + json_bytes(locations).decode() + "\n\n" + prompt
                    if task.output_mode == "prompt_only_json":
                        prompt += "\n\nReturn only JSON matching:\n" + json_bytes(task.output_schema).decode()
                    call_options = dict(transport=transport, program=program, model=options["model_id"],
                        effort=options["reasoning_profile"], cwd=cwd, materials=material_dir, temporary=temporary,
                        control=control, prompt=prompt, native_project=native_project, codex_execution_mode=codex_execution_mode,
                        command_permits=command_permits, connections=connections, dependencies=dependencies)
                    def assemble(disabled_mcp=()):
                        planned = json.loads(json_bytes(configuration_for_call(task,
                            **{key: value for key, value in call_options.items() if key not in {"prompt", "control"}},
                            disabled_mcp=disabled_mcp)))
                        expected = launch_expectation(task, planned, control=control, cwd=cwd, prompt=prompt,
                            connections=connections, timeout_seconds=options["run_timeout_seconds"])
                        return planned, expected, prepare_call(task, **call_options, disabled_mcp=disabled_mcp)
                    planned, expected, call = assemble()
                    inventory_error = None
                    if transport == "codex_cli":
                        def inventory(argv, *, omit_declared=False):
                            overrides = []
                            for index, arg in enumerate(argv[:-1]):
                                if arg == "-c" and not (omit_declared and argv[index + 1].startswith("mcp_servers.")):
                                    overrides += [arg, argv[index + 1]]
                            rows = json.loads(probe([str(program), *overrides, "mcp", "list", "--json"], private=True).stdout)
                            if not isinstance(rows, list) or any(not isinstance(row, dict) or type(row.get("name")) is not str
                                                                 or type(row.get("enabled")) is not bool for row in rows):
                                raise ValueError("Codex MCP inventory has an unexpected shape")
                            return {row["name"] for row in rows if row["enabled"]}
                        # Discovery must use the same feature/context overrides as
                        # exec; otherwise builtin app servers can become phantom
                        # mcp_servers tables with no native transport.
                        disabled = sorted(inventory(call.argv, omit_declared=True) - set(connections))
                        planned, expected, call = assemble(disabled)
                        try:
                            if inventory(call.argv) != set(connections):
                                raise ValueError("Codex would enable a different MCP server set")
                        except (Exception, KeyboardInterrupt) as exc:
                            inventory_error = exc
                    record["configuration"] = planned
                    record["launch"] = capture_launch(call, expected, transport=transport, control=control, cwd=cwd,
                        timeout_seconds=options["run_timeout_seconds"])
                    atomic_write(attempt / "input.json", input_bytes)
                    atomic_write(attempt / "prompt.txt", prompt.encode("utf-8"))
                    atomic_write(run_path, json_bytes(record))
                    if record["launch"]["check"]["status"] != "matched":
                        paths = ", ".join(row["path"] for row in record["launch"]["check"]["differences"])
                        raise LaunchConfigurationMismatch("final CLI assembly did not match the resolved request: " + paths)
                    if inventory_error is not None:
                        raise inventory_error
                    channel = CliProgressChannel(progress_observer) if progress_observer else None
                    record["launch"]["dispatch"] = "attempted"
                    atomic_write(run_path, json_bytes(record))
                    outcome = owned_process(argv=call.argv, prompt=call.stdin, cwd=cwd,
                        timeout_seconds=options["run_timeout_seconds"], environment=environment,
                        deadline_monotonic=deadline, user_cancel_requested=cancel_requested,
                        progress_channel=channel, contain_process_tree=True)
                    log.update(captured_cli_streams(outcome), exit_code=outcome.returncode,
                               output_streams_closed=getattr(outcome, "output_streams_closed", True))
                    if outcome.returncode:
                        raise subprocess.CalledProcessError(outcome.returncode, call.argv, output=outcome.stdout, stderr=outcome.stderr)
                    if HOST_PLATFORM.material_tree_state(material_dir) != before_materials:
                        raise ValueError("read-only material bytes or attributes changed")
                    output, usage, observed = parse_response(transport, outcome.stdout_bytes,
                        model=options["model_id"], output_mode=task.output_mode, provider_log=log, native_project=native_project)
                    if transport == "codex_cli":
                        from .invocation.invocation_schema_projection import normalize_codex_native_output
                        output = normalize_codex_native_output(payload=output, canonical_schema=task.output_schema)
                    Draft202012Validator(task.output_schema).validate(output)
                    atomic_write(attempt / "output.json", json_bytes(output))
                    record.update(status="completed", output=output, usage=usage, usage_format="normalized_tokens_v1", observed_model=observed)
            except (Exception, KeyboardInterrupt) as exc:
                if hasattr(exc, "stdout_bytes"):
                    log.update(captured_cli_streams(exc))
                log["cleanup_error"] = getattr(exc, "cleanup_error", None) or log.get("cleanup_error")
                log["stop_confirmed"] = log["stop_confirmed"] and not bool(log["cleanup_error"])
                message = str(exc)
                if isinstance(exc, subprocess.TimeoutExpired):
                    message = "CLI exceeded its execution deadline"
                elif isinstance(exc, subprocess.CalledProcessError) and not isinstance(exc, CliProcessError):
                    message = f"CLI exited with status {exc.returncode}"
                record.update(status="cancelled" if record["status"] == "cancelled" or isinstance(exc, (KeyboardInterrupt, CliProcessInterrupted)) else "failed",
                    failure_detail={"error_type": type(exc).__name__, "message": message,
                                    "stop_reason": getattr(exc, "stop_reason", None)})
            record["ended_at_utc"] = utc_now_instant()
            record["process"] = {key: log.get(key) for key in ("stop_confirmed", "exit_code", "cleanup_error", "output_streams_closed")}
            record["execution_log"] = {"attempts": [{"attempt_id": attempt_id, "provider_log": log,
                                                       "failure_detail": record["failure_detail"]}]}
            from .trace_observation import build_tool_trace
            record["tool_trace"] = build_tool_trace(record)
            if declared:
                reason = ({"error_type": "RunCancelled", "message": "run cancelled"} if record["status"] == "cancelled"
                          else {"error_type": "StopUnconfirmed", "message": "process stop is unconfirmed"} if not log["stop_confirmed"] else None)
                try:
                    record["deliverables"] = capture_deliverables(project, attempt, declared,
                        max_file_bytes=max_deliverable_bytes, max_total_bytes=max_deliverable_total_bytes,
                        skip_reason=reason, cancel_requested=cancel_requested)
                except (Exception, KeyboardInterrupt) as exc:
                    record["deliverables"] = [{"declared_path": name, "snapshot_path": None,
                        "status": "cancelled" if isinstance(exc, KeyboardInterrupt) else "capture_failed",
                        "error": {"error_type": type(exc).__name__, "message": str(exc)}} for name in declared]
            if log["stop_confirmed"]:
                try:
                    _seal_attempt_workspace_locked(attempt, attempt_id=attempt_id, effective_at_utc=utc_now_instant())
                    record["attempt_workspaces"][0]["sealed"] = True
                except (OSError, AttemptWorkspaceConflictError) as exc:
                    record["attempt_workspaces"][0]["seal_error"] = str(exc)
            # The first visible record, sealing and both final snapshots share one lease.
            snapshot = json_bytes(record)
            atomic_write(archive_path, snapshot)
            atomic_write(run_path, snapshot)
            return record
