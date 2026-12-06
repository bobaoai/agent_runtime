"""Behavior regressions from the first minimal-core review."""
from dataclasses import replace
import errno
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest

from agent_runtime import run_task, inspect_test_run_record
from agent_runtime import definitions, providers, runtime
from agent_runtime.definitions import json_bytes, ordinary_path, exclusive_file, read_json
from test_runtime import task, FakeCLI


def test_agy_fallback_handles_missing_installation_and_native_path(tmp_path):
    assert providers.installed_agy_program({}) is None
    if os.name == "nt":
        program = tmp_path / "agy/bin/agy.exe"
        program.parent.mkdir(parents=True)
        program.write_bytes(b"fixture")
        assert Path(providers.installed_agy_program({"LocalAppData": str(tmp_path)})) == program


@pytest.mark.parametrize("transport,preset", [
    (transport, preset) for transport in ("claude_cli", "codex_cli", "antigravity_cli")
    for preset in ("structured_output", "file_review", "code_change", "mcp_data")
    if transport != "antigravity_cli" or preset in {"structured_output", "file_review"}
])
def test_every_preset_defaults_to_no_os_sandbox(tmp_path, task, transport, preset):
    task = replace(task, preset=preset, mcp_connections=("probe",) if preset == "mcp_data" else ())
    cwd, materials, temporary, control = [tmp_path / name for name in ("work", "materials", "temp", "control")]
    for folder in (cwd, materials, temporary, control):
        folder.mkdir()
    call = providers.prepare_call(task, transport=transport, program="native.exe", model="model", effort="low",
        cwd=cwd, materials=materials, temporary=temporary, control=control, prompt="task",
        connections={"probe": {"config": {"command": "fixture"}, "environment_keys": []}} if preset == "mcp_data" else {})
    assert call.configuration["sandbox_enabled"] is False
    if transport == "codex_cli":
        assert call.argv[call.argv.index("-s") + 1] == "danger-full-access"
        assert not any(arg.startswith(("default_permissions=", "permissions.agent_runtime.")) for arg in call.argv)
    elif transport == "claude_cli":
        assert call.configuration["settings"]["sandbox"]["enabled"] is False
        assert "Bash" not in call.argv[call.argv.index("--tools") + 1].split(",")
        wire_rules = call.argv[call.argv.index("--allowedTools") + 1:call.argv.index("--settings")]
        assert call.configuration["allowed_tools"] == ([] if wire_rules == [""] else wire_rules)
    else:
        assert call.configuration["settings"]["enableTerminalSandbox"] is False
        assert "command(*)" in call.configuration["settings"]["permissions"]["deny"]
        agent = (cwd / ".agents/agents/agent-runtime-task.md").read_text(encoding="utf-8")
        assert 'commandExecutionPolicy: "off"' in agent
        assert "run_command" not in agent and "command_status" not in agent
        if preset == "file_review":
            assert "Use native file read/write tools directly" in agent


@pytest.mark.parametrize("transport,permit", [("claude_cli", "python *"),
                                             ("antigravity_cli", r"regex:^python script\.py$")])
def test_explicit_command_permit_keeps_native_execution_available(tmp_path, task, transport, permit):
    cwd, materials, temporary, control = [tmp_path / name for name in ("work", "materials", "temp", "control")]
    for folder in (cwd, materials, temporary, control):
        folder.mkdir()
    call = providers.prepare_call(replace(task, preset="file_review"), transport=transport,
        program="native.exe", model="model", effort="low", cwd=cwd, materials=materials,
        temporary=temporary, control=control, prompt="task", command_permits=(permit,))
    if transport == "claude_cli":
        assert "Bash" in call.argv[call.argv.index("--tools") + 1].split(",")
        assert f"Bash({permit})" in call.argv
    else:
        permissions = call.configuration["settings"]["permissions"]
        assert f"command({permit})" in permissions["allow"]
        assert "command(*)" not in permissions["deny"]
        agent = (cwd / ".agents/agents/agent-runtime-task.md").read_text(encoding="utf-8")
        assert 'commandExecutionPolicy: "auto"' in agent and "run_command" in agent


@pytest.mark.parametrize("status", ["SUCCESS", "ERROR"])
def test_antigravity_missing_output_reports_native_denied_actions(status):
    events = [{"event": "init", "init": {"agent": "agent-runtime-task", "model": "model"}},
              {"event": "result", "result": {"status": status, "response": "", "denied_actions": [
                  {"action": "command", "display_name": "Bash"}]}}]
    with pytest.raises(ValueError, match='denied_actions:.*"action": "command".*"display_name": "Bash"'):
        providers.parse_response("antigravity_cli", b"\n".join(map(json_bytes, events)),
                                 model="model", output_mode="native_structured_output")


def test_antigravity_recovered_denial_does_not_override_valid_output():
    events = [{"event": "init", "init": {"agent": "agent-runtime-task", "model": "model"}},
              {"event": "result", "result": {"status": "SUCCESS", "structured_output": {"value": "ok"},
                                             "denied_actions": [{"action": "command"}]}}]
    value, _, _ = providers.parse_response("antigravity_cli", b"\n".join(map(json_bytes, events)),
                                           model="model", output_mode="native_structured_output")
    assert value == {"value": "ok"}


def test_path_check_ignores_host_ancestors_and_accepts_cloud_tags(tmp_path, monkeypatch):
    selected = tmp_path / "cloud.txt"
    selected.write_text("body")
    original = Path.lstat

    def tagged(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == selected or path == tmp_path.parent:
            return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0x9000001A)
        return info

    monkeypatch.setattr(Path, "lstat", tagged)
    assert ordinary_path(selected, root=tmp_path) == selected.resolve()
    assert ordinary_path(selected) == selected.resolve()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_chosen_root_can_have_a_mount_ancestor_but_child_junction_cannot_escape(tmp_path):
    import _winapi
    physical = tmp_path / "physical"
    physical.mkdir()
    (physical / "file.txt").write_text("data")
    mount = tmp_path / "mount"
    _winapi.CreateJunction(str(physical), str(mount))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("outside")
    child = physical / "escape"
    _winapi.CreateJunction(str(outside), str(child))
    try:
        assert ordinary_path(mount / "file.txt", root=mount) == physical / "file.txt"
        with pytest.raises(ValueError, match="link|junction"):
            ordinary_path(mount / "escape/secret.txt", root=mount)
    finally:
        os.rmdir(child)
        os.rmdir(mount)


def test_dangling_lock_path_is_checked_before_open(tmp_path, monkeypatch):
    path = tmp_path / "dangling.lock"
    monkeypatch.setattr(os.path, "lexists", lambda value: True if Path(value) == path else False)
    monkeypatch.setattr(definitions, "ordinary_path", lambda value, **kw: (_ for _ in ()).throw(ValueError("link refused")))
    with pytest.raises(ValueError, match="link refused"):
        with exclusive_file(path):
            pass
    assert not path.exists()


@pytest.mark.parametrize("models,source", [([], "initialization"), (["model", "model[1m]"], "assistant")])
def test_claude_model_observation_keeps_name_and_source(models, source):
    raw_usage = {"input_tokens": 14, "cache_read_input_tokens": 30, "cache_creation_input_tokens": 4, "output_tokens": 2}
    events = [{"type": "system", "subtype": "init", "model": "model[1m]"}]
    events += [{"type": "assistant", "message": {"model": model}} for model in models]
    events += [{"type": "result", "subtype": "success", "is_error": False,
                "structured_output": {"value": "ok"}, "usage": raw_usage}]
    log = {}
    _, usage, observed = providers.parse_response("claude_cli", b"\n".join(map(json_bytes, events)),
        model="model[1m]", output_mode="native_structured_output", provider_log=log)
    assert observed == "model" and log["model_observation_source"] == source
    assert usage["input_tokens"] == 48 and log["raw_usage"] == raw_usage


@pytest.mark.parametrize("transport,raw,expected", [
    ("claude_cli", {"input_tokens": 14, "cache_read_input_tokens": 82267, "cache_creation_input_tokens": 20992,
                     "output_tokens": 80, "iterations": [{"input_tokens": 999999}]}, (103273, 14, 82267, 20992, 80)),
    ("codex_cli", {"input_tokens": 53411, "cached_input_tokens": 31360, "cache_write_input_tokens": 0,
                    "output_tokens": 32}, (53411, 22051, 31360, 0, 32)),
    ("antigravity_cli", {"input_tokens": 9822, "cache_read_tokens": 6858, "output_tokens": 240,
                          "thinking_tokens": 200, "total_tokens": 10062}, (9822, 2964, 6858, None, 240)),
])
def test_usage_uses_one_cross_provider_input_total(transport, raw, expected):
    result = providers.normalize_usage(transport, raw)
    assert tuple(result[key] for key in ("input_tokens", "ordinary_input_tokens", "cache_read_tokens", "cache_creation_tokens", "output_tokens")) == expected


def test_missing_usage_is_unknown_not_zero():
    assert set(providers.normalize_usage("claude_cli", {}).values()) == {None}


def test_task_schema_checks_real_ref_nodes_without_treating_property_names_as_refs(task):
    replace(task, input_schema={"type": "object", "properties": {"$ref": {"type": "string"}}}).validate()
    with pytest.raises(ValueError, match="locally"):
        replace(task, input_schema={"type": "object", "properties": {"value": {"$ref": "https://example.invalid/schema"}}}).validate()


@pytest.mark.skipif(os.name != "nt", reason="Windows material metadata")
def test_cloud_material_is_readable_without_allowing_path_reparse(tmp_path, monkeypatch):
    from agent_runtime.invocation import invocation_windows_host_operation as native
    path = tmp_path / "cloud.txt"
    path.write_bytes(b"local hydrated content")
    original = native.os.lstat
    def tagged(selected, *args, **kwargs):
        info = original(selected, *args, **kwargs)
        if Path(selected) == path:
            return SimpleNamespace(st_mode=info.st_mode, st_reparse_tag=0x9000101A, st_file_attributes=0x400)
        return info
    monkeypatch.setattr(native.os, "lstat", tagged)
    assert native._read_ordinary(path) == b"local hydrated content"


def test_environment_merge_is_case_insensitive_without_changing_spelling():
    from agent_runtime.invocation.invocation_host_platform_selection import merge_environment
    result = merge_environment({"Path": "old", "SomeVar": "one"}, {"PATH": "new", "SOMEVAR": "two"}, case_insensitive=True)
    assert result == {"Path": "new", "SomeVar": "two"}


@pytest.mark.parametrize("key,value", [("A=B", "x"), ("A\0", "x"), ("A", "x\0")])
def test_invalid_environment_cannot_enter_native_block(key, value):
    from agent_runtime.invocation.invocation_host_platform_selection import merge_environment
    with pytest.raises(ValueError, match="environment"):
        merge_environment({}, {key: value})


@pytest.mark.skipif(os.name != "nt", reason="native Windows PATH resolution")
def test_native_program_resolves_a_quoted_path_entry(tmp_path):
    from agent_runtime.invocation.invocation_windows_host_operation import native_program
    program = tmp_path / "test tool.exe"
    program.write_bytes(b"fixture")
    assert Path(native_program(["test tool"], cwd=tmp_path, environment={"Path": f'"{tmp_path}"'})) == program


def test_empty_path_has_no_implicit_current_directory(tmp_path, task, monkeypatch):
    monkeypatch.setenv("PATH", "")
    cli = FakeCLI()
    result = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=cli)
    assert result["status"] == "completed", result["failure_detail"]
    assert "" not in cli.calls[0]["environment"]["PATH"].split(os.pathsep)


def test_final_record_and_attempt_archive_agree(tmp_path, task):
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    row = record["attempt_workspaces"][0]
    assert row["archive_path"]
    assert read_json(row["archive_path"]) == read_json(record["record_path"]) == record
    inspected = inspect_test_run_record(record)
    assert inspected["attempts"][0]["archive_exists"] and row["sealed"]


def test_missing_mcp_connection_has_actionable_error(tmp_path, task):
    project = tmp_path / "project"
    project.mkdir()
    runner = FakeCLI()
    with pytest.raises(ValueError, match="missing.*config.json"):
        run_task(tmp_path / "host", replace(task, preset="mcp_data", mcp_connections=("missing",)), {},
            project_directory=project, cli_path=sys.executable, process_runner=runner)
    assert not runner.calls and not (tmp_path / "host/.runtime/attempt_workspaces").exists()


def test_request_lock_conflict_is_reported_as_busy(tmp_path, task):
    lock = tmp_path / ".runtime/requests/shared.lock"
    with exclusive_file(lock):
        with pytest.raises(RuntimeError, match="request_id.*already"):
            run_task(tmp_path, task, {}, request_id="shared", cli_path=sys.executable, process_runner=FakeCLI())


def test_files_view_refuses_unowned_root(tmp_path):
    (tmp_path / "unrelated.txt").write_text("private")
    record = {"status": "completed", "persistence": "local", "attempt_workspaces": [
        {"attempt_id": "attempt_unowned", "workspace_path": str(tmp_path)}]}
    with pytest.raises(ValueError, match="ownership|marker"):
        inspect_test_run_record(record, view="files")


def test_files_view_has_explicit_read_budget(tmp_path, task):
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    with pytest.raises(ValueError, match="limit"):
        inspect_test_run_record(record, view="files", max_bytes=1)


def test_replay_cannot_follow_a_record_pointer_outside_runtime_root(tmp_path, task):
    root = tmp_path / "host"
    cli = FakeCLI()
    record = run_task(root, task, {}, request_id="replay", cli_path=sys.executable, process_runner=cli)
    external = tmp_path / "external.json"
    external.write_bytes(json_bytes(record))
    request_path = root / ".runtime/requests/replay.json"
    request = read_json(request_path)
    request["record_path"] = str(external)
    request_path.write_bytes(json_bytes(request))
    with pytest.raises(ValueError, match="leaves"):
        run_task(root, task, {}, request_id="replay", cli_path=sys.executable, process_runner=cli)
    assert len(cli.calls) == 1


def test_dangling_record_out_is_refused_before_definition_or_provider(tmp_path, monkeypatch, capsys):
    from agent_runtime import cli
    output = tmp_path / "dangling.json"
    exists = os.path.lexists
    monkeypatch.setattr(os.path, "lexists", lambda path: True if Path(path) == output else exists(path))
    assert cli.run_main(["--root", str(tmp_path), "--workflow", "absent", "--input", str(tmp_path / "input.json"),
                         "--record-out", str(output)]) == 1
    assert "already exists" in capsys.readouterr().err


def test_database_variable_cannot_also_be_forwarded_to_mcp(tmp_path, monkeypatch):
    from agent_runtime.legacy import load_postgres_task
    monkeypatch.setenv("REVIEW_DB", "synthetic-dsn")
    config = tmp_path / ".runtime/config.json"
    config.parent.mkdir()
    config.write_bytes(json_bytes({"mcp_servers": {"claude_cli": {"example": {
        "config": {"type": "stdio", "command": "fixture"}, "environment_keys": ["REVIEW_DB"]}}}}))
    with pytest.raises(ValueError, match="forwarded"):
        load_postgres_task(tmp_path, {"workflow_release_ref": "workflow:test", "workflow_release_sha256": "a" * 64},
                           database_url_env="REVIEW_DB", schema="test")


def test_legacy_database_connection_is_bounded_and_uses_utf8_utc(tmp_path, monkeypatch):
    import psycopg
    from agent_runtime.legacy import load_postgres_task
    captured = {}
    monkeypatch.setenv("REVIEW_DB", "synthetic-dsn")
    def connect(dsn, **kwargs):
        captured.update(kwargs)
        raise OSError("connection probe stopped")
    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(OSError, match="probe stopped"):
        load_postgres_task(tmp_path, {"workflow_release_ref": "workflow:test", "workflow_release_sha256": "a" * 64},
                           database_url_env="REVIEW_DB", schema="test")
    assert captured == {"connect_timeout": 8, "options": "-c client_encoding=UTF8 -c timezone=UTC"}


@pytest.mark.skipif(os.name != "nt", reason="native Windows handles")
def test_native_start_failure_closes_job_even_when_a_pipe_close_fails(tmp_path, monkeypatch):
    from agent_runtime.invocation import invocation_windows_process as native
    create_job, close_handle, fdopen = native._create_job, native._close_handle, native.os.fdopen
    jobs, closed = [], []
    calls = 0
    def job(*args):
        handle = create_job(*args)
        jobs.append(handle)
        return handle
    def close(handle):
        closed.append(handle)
        return close_handle(handle)
    class FailingClose:
        def __init__(self, stream):
            self.stream = stream
        def close(self):
            self.stream.close()
            raise OSError("secondary pipe close failure")
    def open_stream(fd, mode):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("primary stream construction failure")
        stream = fdopen(fd, mode)
        return FailingClose(stream) if calls == 1 else stream
    monkeypatch.setattr(native, "_create_job", job)
    monkeypatch.setattr(native, "_close_handle", close)
    monkeypatch.setattr(native.os, "fdopen", open_stream)
    try:
        with pytest.raises(OSError, match="primary stream construction failure") as error:
            native.create_contained_process([sys.executable, "-c", "import time;time.sleep(60)"],
                                             cwd=tmp_path, environment=dict(os.environ))
        assert jobs and jobs[0] in closed
        assert "secondary pipe close failure" in error.value.cleanup_error
    finally:
        for handle in jobs:
            if handle not in closed:
                native._terminate_job(handle, 1)
                close_handle(handle)
