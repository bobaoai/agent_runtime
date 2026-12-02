"""Persist evidence from resolution/CLI assembly, not a later reread of configuration."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tomllib

from agent_runtime import cli, inspect_test_run_record, register_task, run_task, runtime
from agent_runtime.definitions import digest, json_bytes, read_json
from test_runtime import task, FakeCLI
import pytest


def test_cli_sources_follow_actual_precedence_and_survive_config_changes(tmp_path, task, monkeypatch, capsys):
    register_task(tmp_path, task)
    folder = tmp_path / ".runtime/execution_parameters"
    (folder / "workflows").mkdir(parents=True)
    workspace = folder / "workspace.json"
    specific = folder / "workflows" / (task.task_id + ".json")
    workspace.write_bytes(json_bytes({"schema_version": "runtime_execution_parameters_v2",
        "transport_kind": "claude_cli", "model_id": "workspace-model", "reasoning_profile": "high", "run_timeout_seconds": 81}))
    specific.write_bytes(json_bytes({"schema_version": "runtime_execution_parameters_v2", "model_id": "task-model"}))
    native = FakeCLI()
    original = runtime.run_task
    monkeypatch.setattr(runtime, "run_task", lambda *args, **kwargs: original(*args, **kwargs, process_runner=native))
    payload = tmp_path / "input.json"
    payload.write_text("{}")
    assert cli.run_main(["--root", str(tmp_path), "--task", task.task_id, "--input", str(payload),
                         "--transport", "claude_cli", "--effort", "low", "--cli", sys.executable]) == 0
    record = json.loads(capsys.readouterr().out)
    expected = {"transport_kind": {"layer": "call", "file": None}, "model_id": {"layer": "workflow", "file": str(specific)},
        "reasoning_profile": {"layer": "call", "file": None}, "run_timeout_seconds": {"layer": "workspace", "file": str(workspace)}}
    assert record["execution_parameter_sources"] == expected
    actual = native.calls[0]
    assert actual["argv"][actual["argv"].index("--model") + 1] == record["model"] == "task-model"
    assert actual["argv"][actual["argv"].index("--effort") + 1] == record["effort"] == "low"
    assert actual["timeout_seconds"] == record["run_timeout_seconds"] == 81
    workspace.write_text("{}"); specific.unlink()
    assert cli.inspect_main(["--record", record["record_path"]]) == 0
    observed = json.loads(capsys.readouterr().out)
    assert observed["execution_parameter_sources"] == expected and observed["run_timeout_seconds"] == 81


def test_old_replay_does_not_invent_missing_evidence(tmp_path, task):
    native = FakeCLI()
    kwargs = dict(cli_path=sys.executable, process_runner=native, request_id="old_record")
    record = run_task(tmp_path, task, {}, **kwargs)
    assert all(value == {"layer": "default", "file": None} for value in record["execution_parameter_sources"].values())
    record.pop("execution_parameter_sources"); record.pop("run_timeout_seconds")
    record["configuration"].pop("mcp_connection_sha256")
    record["runtime_version"] = "0.3.0.dev2"
    for path in (record["record_path"], record["attempt_workspaces"][0]["archive_path"]):
        Path(path).write_bytes(json_bytes(record))
    assert run_task(tmp_path, task, {}, **kwargs) == record
    assert len(native.calls) == 1
    inspected = inspect_test_run_record(record["record_path"])
    assert inspected["execution_parameter_sources"] is None and inspected["run_timeout_seconds"] is None


@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_mcp_hash_matches_final_cli_object_without_secret_values(tmp_path, task, monkeypatch, transport):
    task = replace(task, preset="mcp_data", mcp_connections=("picked",))
    project = tmp_path / "project"
    project.mkdir()
    config = {"command": sys.executable, "args": ["-c", "print('selected')"]}
    if transport == "codex_cli":
        config.update(env_vars=["EVIDENCE_CANARY"], enabled=False)
    else:
        config["env"] = {"TEST_TOKEN": "${EVIDENCE_CANARY}"}
    monkeypatch.setenv("EVIDENCE_CANARY", "private-value-not-in-evidence")
    root = tmp_path / "host"
    (root / ".runtime").mkdir(parents=True)
    (root / ".runtime/config.json").write_bytes(json_bytes({"mcp_servers": {transport: {
        "picked": {"config": config, "environment_keys": ["EVIDENCE_CANARY"]},
        "unselected": {"config": {"command": "not-used"}, "environment_keys": []}}}}))
    rendered = []
    class ObservingCLI(FakeCLI):
        def __call__(self, **kw):
            argv = kw["argv"]
            if "mcp" in argv and "list" in argv:
                rows = [{"name": "host_unselected", "enabled": "mcp_servers.host_unselected.enabled=false" not in argv}]
                if any(arg.startswith("mcp_servers.picked=") for arg in argv):
                    rows.append({"name": "picked", "enabled": True})
                body = json_bytes(rows)
                result = subprocess.CompletedProcess(argv, 0, body.decode(), "")
                result.stdout_bytes, result.stderr_bytes, result.output_streams_closed = body, b"", True
                return result
            if "--version" not in argv:
                if transport == "claude_cli":
                    rendered.append(read_json(argv[argv.index("--mcp-config") + 1])["mcpServers"]["picked"])
                else:
                    option = next(arg for arg in argv if arg.startswith("mcp_servers.picked="))
                    rendered.append(tomllib.loads(option)["mcp_servers"]["picked"])
            return super().__call__(**kw)
    record = run_task(root, task, {}, transport=transport, model="test-model", effort="low", timeout=71,
                      project_directory=project, native_project=True, cli_path=sys.executable, process_runner=ObservingCLI())
    assert record["status"] == "completed", record["failure_detail"]
    assert record["configuration"]["mcp_connection_sha256"] == {"picked": digest(json_bytes(rendered[0]))}
    assert all(item["layer"] == "call" for item in record["execution_parameter_sources"].values())
    assert "private-value-not-in-evidence" not in json_bytes(record).decode()
    if transport == "codex_cli":
        assert rendered[0]["enabled"] is True and config["enabled"] is False
    saved = inspect_test_run_record(record["record_path"])
    assert saved["configuration"]["mcp_connection_sha256"] == record["configuration"]["mcp_connection_sha256"]
