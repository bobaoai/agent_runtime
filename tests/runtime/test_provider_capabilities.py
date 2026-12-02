from dataclasses import replace
import json
import sys

import pytest

from agent_runtime import cli, run_task
from agent_runtime.providers import parse_response, provider_capabilities
from agent_runtime.definitions import json_bytes
from test_runtime import task, FakeCLI


def test_capabilities_match_preflight_without_starting_cli(tmp_path, task, capsys):
    assert cli.inspect_main(["--providers"]) == 0
    assert json.loads(capsys.readouterr().out)["providers"] == provider_capabilities()
    fake = FakeCLI()
    with pytest.raises(ValueError, match="does not support preset"):
        run_task(tmp_path, replace(task, preset="mcp_data", mcp_connections=("db",)), {},
                 transport="antigravity_cli", model="test-model", effort="low", process_runner=fake)
    with pytest.raises(ValueError, match="per-call command permits"):
        run_task(tmp_path, replace(task, preset="file_review"), {}, transport="codex_cli", model="test-model", effort="low", command_permits=["python *"], process_runner=fake)
    assert not fake.calls and not (tmp_path / ".runtime").exists()


@pytest.mark.parametrize("permits", [(), (r"regex:^python proof\.py$",)])
def test_agy_native_project_does_not_write_agent_or_expand_command_permission(tmp_path, task, permits):
    project = tmp_path / "project"
    project.mkdir()
    instructions = project / "AGENTS.md"
    instructions.write_text("Project-owned instructions")
    fake = FakeCLI()
    record = run_task(tmp_path / "host", replace(task, preset="code_change"), {}, transport="antigravity_cli",
        model="test-model", effort="low", native_project=True, project_directory=project,
        command_permits=permits, cli_path=sys.executable, process_runner=fake)
    assert record["status"] == "completed", record["failure_detail"]
    assert "--agent" not in fake.calls[0]["argv"] and "--disable-slash-commands" not in fake.calls[0]["argv"]
    settings = record["configuration"]["settings"]
    assert settings["enableTerminalSandbox"] is False
    assert settings["toolPermission"] == "request-review"
    assert "mcp(*)" in settings["permissions"]["deny"]
    assert ("command(*)" in settings["permissions"]["deny"]) == (not permits)
    assert not (project / ".agents/agents").exists()
    assert instructions.read_text() == "Project-owned instructions"


def test_default_agy_agent_is_accepted_only_for_native_project():
    raw = b"\n".join(json_bytes(row) for row in [
        {"event": "init", "init": {"model": "test-model"}},
        {"event": "result", "result": {"status": "SUCCESS", "structured_output": {"ok": True}}}])
    with pytest.raises(ValueError, match="agent or model"):
        parse_response("antigravity_cli", raw, model="test-model", output_mode="native_structured_output")
    assert parse_response("antigravity_cli", raw, model="test-model", output_mode="native_structured_output", native_project=True)[0] == {"ok": True}


def test_agy_inconsistent_usage_preserves_success_and_raw_counters():
    usage = {"input_tokens": 14507, "output_tokens": 174, "thinking_tokens": 0,
             "cache_read_tokens": 16164, "total_tokens": 14681}
    raw = b"\n".join(json_bytes(row) for row in [
        {"event": "init", "init": {"model": "test-model"}},
        {"event": "result", "result": {"status": "SUCCESS", "structured_output": {"ok": True}, "usage": usage}}])
    log = {}
    output, normalized, _ = parse_response("antigravity_cli", raw, model="test-model",
        output_mode="native_structured_output", native_project=True, provider_log=log)
    assert output == {"ok": True} and log["raw_usage"] == usage and log["usage_diagnostics"]
    assert normalized["output_tokens"] == 174
    assert all(normalized[key] is None for key in ("input_tokens", "cache_read_tokens", "ordinary_input_tokens", "cache_creation_tokens"))
