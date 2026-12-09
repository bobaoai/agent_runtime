"""Public check/run parity and explicit business environment, without model substitutes claiming live acceptance."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import sys

import pytest

from agent_runtime import check_task, cli, register_task, run_task
from agent_runtime.call_inputs import RESERVED_ENVIRONMENT, CallValidationError
from agent_runtime.definitions import json_bytes
from test_runtime import task, FakeCLI


def options():
    return {"transport": "claude_cli", "model": "test-model", "effort": "low", "cli_path": sys.executable}


def mcp_root(root, variable):
    (root / ".runtime").mkdir(parents=True, exist_ok=True)
    (root / "project").mkdir(exist_ok=True)
    (root / ".runtime/config.json").write_bytes(json_bytes({"mcp_servers": {"claude_cli": {"selected": {
        "config": {"command": "python", "args": ["server.py"], "env": {"VALUE": "${" + variable + "}"}},
        "environment_keys": [variable]}}}}))


def test_static_check_has_no_processes_or_filesystem_writes(tmp_path, task, monkeypatch):
    from agent_runtime.foundation import foundation_environment_setup as setup
    from agent_runtime.invocation import invocation_process_execution as process
    def forbidden(*args, **kwargs):
        raise AssertionError("static check attempted a write or process")
    monkeypatch.setattr(setup, "_write", forbidden)
    monkeypatch.setattr(process, "run_cli_process", forbidden)
    root = tmp_path / "absent"
    result = check_task(root, task, {}, **options(), agent_environment={"REGION": ""})
    assert result == {"schema_version": "runtime_call_check_v1", "valid": True, "errors": [],
                      "environment_selection": [{"name": "REGION", "source": "call", "selected_by": ["agent"]}]}
    assert not root.exists()


@pytest.mark.parametrize("field,kwargs", [
    ("/agent_environment", {"agent_environment": []}),
    ("/agent_environment", {"agent_environment": {"BAD=NAME": "private-canary"}}),
    ("/agent_environment/KEY", {"agent_environment": {"KEY": None}}),
    ("/agent_environment/KEY", {"agent_environment": {"KEY": "private-canary\0"}}),
    ("/native_project", {"native_project": "false"}),
    ("/codex_execution_mode", {"codex_execution_mode": []}),
    ("/codex_execution_mode", {"codex_execution_mode": "host"}),
    ("/material_root", {"materials": None}),
    ("/command_permits", {"command_permits": "python *"}),
    ("/read_only_dependencies", {"read_only_dependencies": None}),
    ("/timeout", {"timeout": True}),
    ("/cli_path", {"cli_path": ""}),
])
def test_bad_inputs_have_the_same_field_error_before_run(tmp_path, task, field, kwargs):
    args = {**options(), **kwargs}
    result = check_task(tmp_path, task, {}, **args)
    assert result["valid"] is False and result["errors"][0]["field"] == field
    assert result["environment_selection"] == []
    assert "private-canary" not in json_bytes(result).decode()
    with pytest.raises(CallValidationError) as error:
        run_task(tmp_path, task, {}, **args, process_runner=FakeCLI())
    assert error.value.field == field


@pytest.mark.parametrize("name", sorted(RESERVED_ENVIRONMENT))
def test_all_reserved_names_reject_business_override(tmp_path, task, name):
    result = check_task(tmp_path, task, {}, **options(), agent_environment={name.lower(): "canary"})
    assert result["valid"] is False and result["errors"][0]["code"] == "reserved_environment"


def test_business_values_are_explicit_call_local_and_never_recorded(tmp_path, task, monkeypatch):
    monkeypatch.setenv("REGION", "parent")
    monkeypatch.setenv("UNSELECTED_BUSINESS", "not-selected")
    def invoke(index):
        runner = FakeCLI()
        record = run_task(tmp_path / str(index), task, {}, **options(), agent_environment={"REGION": str(index),
            "BUSINESS_SECRET": "private-call-" + str(index), "EMPTY": "", "LITERAL": "中文 $VALUE=${NO_EXPAND}\n=a"}, process_runner=runner)
        assert record["status"] == "completed"
        actual = runner.calls[0]["environment"]
        assert actual["REGION"] == str(index) and actual["EMPTY"] == ""
        assert actual["LITERAL"] == "中文 $VALUE=${NO_EXPAND}\n=a"
        assert "UNSELECTED_BUSINESS" not in actual
        assert "private-call-" not in json_bytes(record).decode()
        request = next((tmp_path / str(index) / ".runtime/requests").glob("*.json"))
        assert "private-call-" not in request.read_text()
        return record
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(invoke, (1, 2)))
    assert os.environ["REGION"] == "parent"
    assert all(row["source"] == "call" for result in results for row in result["environment_selection"])


def test_case_collision_and_definition_store_environment_are_rejected(tmp_path, task):
    if os.name == "nt":
        result = check_task(tmp_path, task, {}, **options(), agent_environment={"KEY": "same", "key": "same"})
        assert result["errors"][0]["code"] == "duplicate_environment"
    (tmp_path / ".runtime").mkdir()
    (tmp_path / ".runtime/config.json").write_bytes(json_bytes({"release_stores": {"shared": {
        "database_url_env": "DEFINITION_DSN", "schema": "definitions"}}}))
    result = check_task(tmp_path, task, {}, **options(), agent_environment={"DEFINITION_DSN": "private-dsn"})
    assert result["errors"][0]["code"] == "reserved_environment"
    assert "private-dsn" not in json_bytes(result).decode()


@pytest.mark.parametrize("parent,explicit,valid,code", [
    (None, None, False, "missing_environment"), ("one", "two", False, "environment_conflict"),
    ("one", "one", True, None), (None, "one", True, None), ("", None, True, None),
])
def test_mcp_business_source_agreement(tmp_path, task, monkeypatch, parent, explicit, valid, code):
    key = "REQUIRED_MCP_VALUE"
    monkeypatch.delenv(key, raising=False)
    if parent is not None:
        monkeypatch.setenv(key, parent)
    mcp_root(tmp_path, key)
    task = replace(task, preset="mcp_data", mcp_connections=("selected",))
    args = {**options(), "project_directory": tmp_path / "project", "agent_environment": None if explicit is None else {key: explicit}}
    report = check_task(tmp_path, task, {}, **args)
    assert report["valid"] is valid
    if not valid:
        assert report["errors"][0]["code"] == code
        with pytest.raises(CallValidationError):
            run_task(tmp_path, task, {}, **args, process_runner=FakeCLI())
    else:
        runner = FakeCLI()
        record = run_task(tmp_path, task, {}, **args, process_runner=runner)
        assert runner.calls[0]["environment"][key] == (parent if explicit is None else explicit)
        assert record["environment_selection"] == report["environment_selection"]


def test_environment_changes_request_identity_without_storing_values(tmp_path, task):
    runner = FakeCLI()
    args = {**options(), "request_id": "same", "process_runner": runner}
    record = run_task(tmp_path, task, {}, **args, agent_environment={"VALUE": "first-private-value"})
    assert run_task(tmp_path, task, {}, **args, agent_environment={"VALUE": "first-private-value"}) == record
    with pytest.raises(ValueError, match="different"):
        run_task(tmp_path, task, {}, **args, agent_environment={"VALUE": "second-private-value"})
    assert len(runner.calls) == 1


def test_completed_mcp_replay_does_not_revalidate_current_credentials(tmp_path, task, monkeypatch):
    mcp_root(tmp_path, "REQUIRED_MCP_VALUE")
    monkeypatch.setenv("REQUIRED_MCP_VALUE", "first")
    task = replace(task, preset="mcp_data", mcp_connections=("selected",))
    runner = FakeCLI()
    args = {**options(), "project_directory": tmp_path / "project", "request_id": "same", "process_runner": runner}
    record = run_task(tmp_path, task, {}, **args)
    monkeypatch.delenv("REQUIRED_MCP_VALUE")
    assert run_task(tmp_path, task, {}, **args) == record and len(runner.calls) == 1


def test_check_then_resource_change_is_not_an_execution_permit(tmp_path, task):
    root = tmp_path / "host"
    material = tmp_path / "materials"; material.mkdir(); (material / "file.txt").write_text("material")
    task = replace(task, preset="file_review")
    args = {**options(), "material_root": material, "materials": ["file.txt"]}
    assert check_task(root, task, {}, **args)["valid"]
    (material / "file.txt").unlink()
    with pytest.raises(CallValidationError):
        run_task(root, task, {}, **args, process_runner=FakeCLI())
    assert not root.exists()


def test_cli_check_returns_full_report_without_output_files(tmp_path, task, monkeypatch, capsys):
    registration = register_task(tmp_path, task)
    selection = tmp_path / "selection.json"; selection.write_bytes(json_bytes(registration["selection"]))
    input_path = tmp_path / "input.json"; input_path.write_text("{}")
    monkeypatch.setenv("BUSINESS", "1")
    args = ["--root", str(tmp_path), "--selection", str(selection), "--input", str(input_path), "--cli-path", sys.executable,
            "--transport", "claude_cli", "--model", "test-model", "--effort", "low", "--agent-env", "BUSINESS", "--check",
            "--record-out", str(tmp_path / "not-written.json")]
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    assert cli.run_main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is True and report["errors"] == []
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == before
    monkeypatch.delenv("BUSINESS")
    assert cli.run_main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["valid"] is False and report["errors"][0]["code"] == "missing_environment"
    with pytest.raises(SystemExit) as exc:
        cli.run_main(args + ["--material", "x", "--all-materials"])
    assert exc.value.code == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows environment-name semantics")
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_mcp_reference_names_use_windows_case_rules(tmp_path, task, monkeypatch, transport):
    monkeypatch.setenv("MIXED_CASE", "1")
    (tmp_path / ".runtime").mkdir(); (tmp_path / "project").mkdir()
    config = {"command": "python", "args": ["server.py"]}
    config.update({"env": {"VALUE": "${mixed_case}"}} if transport == "claude_cli" else {"env_vars": ["mixed_case"]})
    (tmp_path / ".runtime/config.json").write_bytes(json_bytes({"mcp_servers": {transport: {"selected": {
        "config": config, "environment_keys": ["MIXED_CASE"]}}}}))
    report = check_task(tmp_path, replace(task, preset="mcp_data", mcp_connections=("selected",)), {},
        **{**options(), "transport": transport}, project_directory=tmp_path / "project")
    assert report["valid"] is True, report


def test_material_directory_and_empty_dependency_are_not_silently_ignored(tmp_path, task):
    material = tmp_path / "materials"; material.mkdir(); (material / "subdir").mkdir()
    task = replace(task, preset="file_review")
    assert check_task(tmp_path / "host", task, {}, **options(), material_root=material, materials=["subdir"])["valid"] is False
    assert check_task(tmp_path / "host", task, {}, **options(), read_only_dependencies=[""])["valid"] is False


def test_invalid_native_reference_does_not_echo_its_value(tmp_path, task):
    (tmp_path / ".runtime").mkdir(); (tmp_path / "project").mkdir()
    (tmp_path / ".runtime/config.json").write_bytes(json_bytes({"mcp_servers": {"codex_cli": {"selected": {
        "config": {"url": "https://example.invalid", "env_http_headers": {"Authorization": "Bearer PRIVATE_REFERENCE_CANARY"}},
        "environment_keys": []}}}}))
    report = check_task(tmp_path, replace(task, preset="mcp_data", mcp_connections=("selected",)), {},
        **{**options(), "transport": "codex_cli"}, project_directory=tmp_path / "project")
    assert report["valid"] is False and "PRIVATE_REFERENCE_CANARY" not in json_bytes(report).decode()


@pytest.mark.parametrize("transport,preset,permits,field", [
    ("codex_cli", "file_review", ["python *"], "/command_permits"),
    ("antigravity_cli", "mcp_data", [], "/task/preset"),
    ("antigravity_cli", "code_change", [], "/native_project"),
])
def test_unsupported_combinations_name_the_actual_input_field(tmp_path, task, transport, preset, permits, field):
    project = tmp_path / "project"; project.mkdir()
    task = replace(task, preset=preset, mcp_connections=("selected",) if preset == "mcp_data" else ())
    report = check_task(tmp_path / "host", task, {}, **{**options(), "transport": transport},
        project_directory=project if preset in {"code_change", "mcp_data"} else None, command_permits=permits)
    assert report["valid"] is False and report["errors"][0]["field"] == field


@pytest.mark.parametrize("kwargs,field", [
    ({"deliverables": [f"out/{i}.txt" for i in range(65)]}, "/deliverables"),
    ({"context_refs": {f"k{i}": i for i in range(33)}}, "/context_refs"),
    ({"context_refs": {"note": "研" * 342}}, "/context_refs"),
    ({"context_refs": {f"k{i}": "x" * 1024 for i in range(16)}}, "/context_refs"),
    ({"context_refs": {"Authorization": "do-not-echo"}}, "/context_refs"),
    ({"max_deliverable_bytes": True}, "/max_deliverable_bytes"),
    ({"max_deliverable_total_bytes": 0}, "/max_deliverable_total_bytes"),
])
def test_output_limits_reject_identically_before_check_or_run(tmp_path, task, monkeypatch, kwargs, field):
    from agent_runtime import runtime
    project = tmp_path / "project"; project.mkdir()
    root = tmp_path / "host"
    task = replace(task, preset="code_change")
    args = {**options(), "project_directory": project, **kwargs}
    def forbidden(*args, **kwargs):
        pytest.fail("invalid input reached the execution environment")
    monkeypatch.setattr(runtime, "setup_runtime", forbidden)
    result = check_task(root, task, {}, **args)
    assert result["valid"] is False and result["errors"][0]["field"] == field
    with pytest.raises(CallValidationError) as error:
        run_task(root, task, {}, **args, process_runner=forbidden)
    assert error.value.as_dict() == result["errors"][0]
    assert not root.exists()


def test_output_count_boundaries_and_independent_byte_budgets_are_valid(tmp_path, task):
    project = tmp_path / "project"; project.mkdir()
    root = tmp_path / "host"
    report = check_task(root, replace(task, preset="code_change"), {}, **options(), project_directory=project,
        deliverables=[f"out/{i}.txt" for i in range(64)], context_refs={f"k{i}": i for i in range(32)},
        max_deliverable_bytes=100, max_deliverable_total_bytes=10)
    assert report["valid"] is True and report["errors"] == []
    assert not root.exists()


@pytest.mark.parametrize("body,field", [
    (None, "/input"), ("{bad json", "/input"), ("[]", "/input_payload"),
    ('{"a/b~c": "not-an-integer"}', "/input_payload/a~1b~0c"),
])
def test_cli_input_file_and_content_errors_have_distinct_locations(tmp_path, task, capsys, body, field):
    task = replace(task, input_schema={"type": "object", "properties": {"a/b~c": {"type": "integer"}}})
    selection = tmp_path / "selection.json"
    selection.write_bytes(json_bytes(register_task(tmp_path, task)["selection"]))
    payload = tmp_path / "input.json"
    if body is not None:
        payload.write_text(body, encoding="utf-8")
    code = cli.run_main(["--root", str(tmp_path), "--selection", str(selection), "--input", str(payload),
        "--cli-path", sys.executable, "--transport", "claude_cli", "--model", "test-model", "--effort", "low", "--check"])
    report = json.loads(capsys.readouterr().out)
    assert code == 1 and report["valid"] is False and report["errors"][0]["field"] == field
    assert not (tmp_path / ".runtime/runs").exists()


@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_static_mcp_check_never_starts_a_process(tmp_path, task, monkeypatch, transport):
    import subprocess
    from agent_runtime.invocation import invocation_process_execution as process
    def forbidden(*args, **kwargs):
        pytest.fail("static check started a Provider or MCP process")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(process, "run_cli_process", forbidden)
    (tmp_path / ".runtime").mkdir(); (tmp_path / "project").mkdir()
    (tmp_path / ".runtime/config.json").write_bytes(json_bytes({"mcp_servers": {transport: {"data": {
        "config": {"command": "deliberately-missing-mcp-server"}, "environment_keys": []}}}}))
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    report = check_task(tmp_path, replace(task, preset="mcp_data", mcp_connections=("data",)), {},
        **{**options(), "transport": transport}, project_directory=tmp_path / "project")
    assert report["valid"] is True
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*")) == before


def test_claude_setup_and_run_keep_the_same_host_directory_and_bash_binding(tmp_path, task, monkeypatch, capsys):
    import subprocess
    from agent_runtime import setup
    config_dir = str(tmp_path / "selected account")
    bash = str(tmp_path / "Git/bin/bash.exe")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", config_dir)
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", bash)
    probes = []
    def probe(**kwargs):
        probes.append(kwargs)
        return subprocess.CompletedProcess(kwargs["argv"], 0, '{"loggedIn": true}', "")
    monkeypatch.setattr(setup, "run_cli_process", probe)
    root = tmp_path / "host"
    assert setup.main(["--root", str(root), "--provider", "claude", "--claude-path", sys.executable]) == 0
    assert json.loads(capsys.readouterr().out)["providers"]["claude_cli"]["login"] == "logged_in"
    runner = FakeCLI()
    record = run_task(root, task, {}, **options(), process_runner=runner)
    assert record["status"] == "completed"
    for call in [*probes, *runner.calls]:
        assert call["environment"]["CLAUDE_CONFIG_DIR"] == config_dir
        assert call["environment"]["CLAUDE_CODE_GIT_BASH_PATH"] == bash
    assert record["environment_selection"] == []  # System binding, not business selection.


@pytest.mark.parametrize("value", ["", "  ", "relative-account", "C:relative-account"])
def test_ambiguous_claude_account_binding_fails_before_setup_check_or_run(tmp_path, task, monkeypatch, capsys, value):
    from agent_runtime import setup
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", value)
    def forbidden(**kwargs):
        pytest.fail("invalid account binding started a process")
    monkeypatch.setattr(setup, "run_cli_process", forbidden)
    root = tmp_path / "host"
    assert setup.main(["--root", str(root), "--provider", "claude", "--claude-path", sys.executable]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "failed" and report["changed_paths"] == []
    checked = check_task(root, task, {}, **options())
    assert checked["valid"] is False and checked["errors"][0]["field"] == "/config/CLAUDE_CONFIG_DIR"
    assert not root.exists()
    with pytest.raises(CallValidationError) as error:
        run_task(root, task, {}, **options(), process_runner=forbidden)
    assert error.value.field == "/config/CLAUDE_CONFIG_DIR"
    assert not (root / ".runtime/runs").exists()  # run may acquire its existing request lock.


@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli", "antigravity_cli"])
def test_claude_config_directory_is_provider_scoped_and_cannot_be_business_override(tmp_path, task, monkeypatch, transport):
    from agent_runtime.call_inputs import prepare_inputs, resolve_startup
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "account"))
    args = {**options(), "transport": transport}
    environment = resolve_startup(prepare_inputs(tmp_path, task, {}, **args))["environment"]
    assert ("CLAUDE_CONFIG_DIR" in environment) is (transport == "claude_cli")
    report = check_task(tmp_path, task, {}, **args, agent_environment={"CLAUDE_CONFIG_DIR": str(tmp_path / "other")})
    assert report["valid"] is False and report["errors"][0]["code"] == "reserved_environment"


def test_mcp_cannot_select_the_claude_account_binding(tmp_path, task, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "account"))
    mcp_root(tmp_path, "CLAUDE_CONFIG_DIR")
    report = check_task(tmp_path, replace(task, preset="mcp_data", mcp_connections=("selected",)), {},
        **options(), project_directory=tmp_path / "project")
    assert report["valid"] is False and report["errors"][0]["code"] == "reserved_environment"
