"""Keep public launch facts intact while hiding explicit credential locations."""
from dataclasses import replace
import json
from pathlib import Path
import sys

import pytest

from agent_runtime import run_task
from agent_runtime.definitions import json_bytes
from agent_runtime.launch import capture_launch, launch_expectation, _arguments
from agent_runtime.providers import configuration_for_call, prepare_call
from test_runtime import task, FakeCLI


def assembled(tmp_path, task, config, transport="claude_cli"):
    for name in ("control", "cwd", "materials", "temp"):
        (tmp_path / name).mkdir(exist_ok=True)
    task = replace(task, preset="mcp_data", mcp_connections=("selected",))
    connections = {"selected": {"config": config, "environment_keys": []}}
    options = dict(transport=transport, program="native.exe", model="test-model", effort="low",
                   cwd=tmp_path / "cwd", materials=tmp_path / "materials", temporary=tmp_path / "temp", connections=connections)
    expected = launch_expectation(task, configuration_for_call(task, **options), control=tmp_path / "control",
        cwd=options["cwd"], prompt="hello", connections=connections, timeout_seconds=60)
    call = prepare_call(task, **options, control=tmp_path / "control", prompt="hello")
    def capture():
        return capture_launch(call, expected, transport=transport, control=tmp_path / "control", cwd=options["cwd"], timeout_seconds=60)
    return call, capture


def test_short_forwarded_value_does_not_destroy_model_or_digest(tmp_path, task, monkeypatch):
    monkeypatch.setenv("MODE", "1")
    (tmp_path / ".runtime").mkdir()
    (tmp_path / "project").mkdir()
    (tmp_path / ".runtime/config.json").write_bytes(json_bytes({"mcp_servers": {"claude_cli": {"selected": {
        "config": {"command": "python", "args": ["server.py"], "env": {"MODE": "${MODE}"}}, "environment_keys": ["MODE"]}}}}))
    runner = FakeCLI()
    record = run_task(tmp_path, replace(task, preset="mcp_data", mcp_connections=("selected",)), {},
        model="claude-opus-5[1m]", effort="low", cli_path=sys.executable, project_directory=tmp_path / "project", process_runner=runner)
    assert record["status"] == "completed"
    assert record["launch"]["parsed"]["options"]["--model"] == "claude-opus-5[1m]"
    assert len(record["launch"]["parsed"]["stdin_sha256"]) == 64
    assert record["launch"]["argv"] == runner.calls[0]["argv"]
    assert runner.calls[0]["environment"]["MODE"] == "1"


@pytest.mark.parametrize("location,value", [
    ("url", "https://:CREDENTIAL_CANARY@host/mcp"),
    ("url", "https://host/mcp?api-key=CREDENTIAL_CANARY"),
    ("url", "https://host/mcp?access_token=CREDENTIAL_CANARY"),
    ("url", "https://host/mcp#token=CREDENTIAL_CANARY"),
    ("args", "--url=https://user:CREDENTIAL_CANARY@host/mcp"),
    ("env", "CREDENTIAL_CANARY_${NAME}"),
    ("headers", "https://user:CREDENTIAL_CANARY@host/${NAME}"),
])
def test_explicit_credential_locations_do_not_leak(tmp_path, task, location, value):
    config = {"command": "python", "args": ["server.py"]}
    config[location] = [value] if location == "args" else {"AUTH": value} if location in {"env", "headers"} else value
    _, capture = assembled(tmp_path, task, config)
    evidence = capture()
    assert evidence["check"]["status"] == "matched"
    assert "CREDENTIAL_CANARY" not in json_bytes(evidence).decode()


def test_native_environment_references_remain_inspectable(tmp_path, task):
    _, capture = assembled(tmp_path, task, {"url": "https://example.invalid/mcp",
        "env_http_headers": {"Authorization": "AUTH_ENV", "X-Api-Key": "KEY_ENV"},
        "bearer_token_env_var": "TOKEN_ENV", "env_vars": ["TOKEN", "NEXT"]}, "codex_cli")
    evidence = capture()
    native = evidence["parsed"]["options"]["-c"]["mcp_servers.selected"]
    assert native["env_http_headers"] == {"Authorization": "AUTH_ENV", "X-Api-Key": "KEY_ENV"}
    assert native["bearer_token_env_var"] == "TOKEN_ENV"
    assert evidence["redactions"] == []


@pytest.mark.parametrize("value", ["${TOKEN}", "Bearer ${TOKEN}", "Basic ${TOKEN}"])
def test_supported_header_references_are_preserved(tmp_path, task, value):
    _, capture = assembled(tmp_path, task, {"type": "http", "url": "https://example.invalid", "headers": {"Authorization": value}})
    evidence = capture()
    assert evidence["parsed"]["files"]["mcp"]["mcpServers"]["selected"]["headers"]["Authorization"] == value
    assert evidence["redactions"] == []


def test_nested_secret_mismatch_keeps_its_difference_and_saved_locations(tmp_path, task):
    call, capture = assembled(tmp_path, task, {"command": "python", "env": {"NESTED": {"a/b~": "expected-canary"}}})
    path = Path(call.argv[call.argv.index("--mcp-config") + 1])
    doc = json.loads(path.read_bytes())
    doc["mcpServers"]["selected"]["env"]["NESTED"]["a/b~"] = "actual-canary"
    path.write_bytes(json_bytes(doc))
    evidence = capture()
    assert evidence["check"]["status"] == "mismatch"
    difference = evidence["check"]["differences"][0]
    assert difference["path"].endswith("/a~1b~0")
    assert difference["expected"] == difference["actual"] == "<redacted>"
    assert not any(row["path"].startswith("/expected/") for row in evidence["redactions"])
    assert all(value not in json_bytes(evidence).decode() for value in ("expected-canary", "actual-canary"))


def test_allow_rules_stop_at_short_flags():
    parsed, _ = _arguments(["claude", "--allowedTools", "Read", "-p", "--model", "m"], "claude_cli")
    assert parsed["options"]["--allowedTools"] == ["Read"] and parsed["options"]["-p"] is True
    with pytest.raises(ValueError):
        _arguments(["claude", "--allowedTools", "Read", "-x"], "claude_cli")


@pytest.mark.parametrize("argv", [None, "not-an-array", [], ["exe", None], ["exe", "--model"]])
def test_invalid_arguments_return_no_partial_snapshot(tmp_path, task, argv):
    call, capture = assembled(tmp_path, task, {"command": "python"})
    call.argv = argv
    evidence = capture()
    assert evidence["check"]["status"] == "invalid"
    assert evidence["argv"] is None and evidence["parsed"] is None and evidence["files"] == []
