"""Final launch facts, independent request checks and failure injection; no real models."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

from agent_runtime import cli, runtime, run_task, inspect_test_run_record, PostgresTestRunArchiveStore, save_test_run_archive, read_test_run_archive
from agent_runtime.definitions import json_bytes
from archive_double import FakeDatabase
from test_runtime import task, FakeCLI


class ObservingCLI(FakeCLI):
    def __call__(self, **kw):
        argv = kw["argv"]
        if "mcp" in argv and "list" in argv:
            overrides = tomllib.loads("\n".join(argv[i + 1] for i, item in enumerate(argv)
                                               if item == "-c" and argv[i + 1].startswith("mcp_servers.")))
            servers = {"host_unselected": {"enabled": True}, **overrides.get("mcp_servers", {})}
            raw = json_bytes([{"name": name, "enabled": item.get("enabled", True)} for name, item in servers.items()])
            result = subprocess.CompletedProcess(argv, 0, raw.decode(), "")
            result.stdout_bytes, result.stderr_bytes, result.output_streams_closed = raw, b"", True
            return result
        if "--version" not in argv:
            self.files = {}
            for flag in ("--mcp-config", "--output-schema", "--json-schema", "--settings"):
                if flag in argv:
                    value = argv[argv.index(flag) + 1]
                    if not value.startswith("{"):
                        self.files[value] = Path(value).read_bytes()
            if "--agent" in argv:
                path = kw["cwd"] / ".agents/agents/agent-runtime-task.md"
                self.files[str(path)] = path.read_bytes()
        return super().__call__(**kw)


def invoke(root, task, transport, executor, *, native=False, mode="host", connection=None, **kwargs):
    project = root / "project"
    project.mkdir(parents=True, exist_ok=True)
    if connection is not None:
        folder = root / ".runtime"
        folder.mkdir(exist_ok=True)
        (folder / "config.json").write_bytes(json_bytes({"mcp_servers": {transport: {"selected": connection}}}))
    return run_task(root, task, {"note": "Unicode 参数"}, transport=transport, model="test-model", effort="low",
        cli_path=sys.executable, process_runner=executor, native_project=native, codex_execution_mode=mode if transport == "codex_cli" else None,
        project_directory=project if task.preset in {"code_change", "mcp_data"} else None, **kwargs)


CASES = [(provider, preset, native, "host", "native_structured_output")
    for provider in ("claude_cli", "codex_cli")
    for preset, native in (("structured_output", False), ("file_review", False), ("code_change", False),
                           ("code_change", True), ("mcp_data", False), ("mcp_data", True))]
CASES += [("antigravity_cli", preset, native, "host", "native_structured_output")
          for preset, native in (("structured_output", False), ("file_review", False), ("code_change", True))]
CASES += [("codex_cli", preset, False, "configured", "native_structured_output") for preset in ("structured_output", "file_review")]
CASES += [("claude_cli", "file_review", False, "host", "prompt_only_json")]


@pytest.mark.parametrize("transport,preset,native,mode,output_mode", CASES)
def test_snapshot_matches_actual_executor_and_survives_control_cleanup(tmp_path, task, capsys, monkeypatch, transport, preset, native, mode, output_mode):
    task = replace(task, preset=preset, output_mode=output_mode, mcp_connections=("selected",) if preset == "mcp_data" else ())
    connection = {"config": {"command": sys.executable, "args": ["server.py"]}, "environment_keys": []} if task.mcp_connections else None
    if transport == "codex_cli" and connection:
        monkeypatch.setenv("TOKEN", "1")
        monkeypatch.setenv("NEXT_NAME", "dev")
        connection["config"].update(env_vars=["TOKEN", "NEXT_NAME"], enabled_tools=["token", "read"])
        connection["environment_keys"] = ["TOKEN", "NEXT_NAME"]
    executor = ObservingCLI()
    record = invoke(tmp_path, task, transport, executor, native=native, mode=mode, connection=connection)
    assert record["status"] == "completed", record["failure_detail"]
    evidence = record["launch"]
    actual = executor.calls[0]
    assert evidence["check"] == {"status": "matched", "differences": []}
    assert evidence["dispatch"] == "attempted" and evidence["redactions"] == []
    assert evidence["argv"] == actual["argv"]
    assert evidence["argv_sha256"] == hashlib.sha256(json_bytes(actual["argv"])).hexdigest()
    assert evidence["parsed"]["stdin_sha256"] == hashlib.sha256(actual["prompt"].encode()).hexdigest()
    for row in evidence["files"]:
        body = executor.files[row["path"]]
        assert row["sha256"] == hashlib.sha256(body).hexdigest()
        assert row["content"] == body.decode() and row["redacted"] is False
        if row["role"] != "agent":
            assert not Path(row["path"]).exists()
    assert cli.inspect_main(["--record", record["record_path"], "--view", "launch"]) == 0
    assert json.loads(capsys.readouterr().out)["launch"] == evidence
    assert "launch" not in inspect_test_run_record(record)
    if transport == "codex_cli" and connection:
        actual_mcp = evidence["parsed"]["options"]["-c"]["mcp_servers.selected"]
        assert actual_mcp["env_vars"] == ["TOKEN", "NEXT_NAME"]
        assert actual_mcp["enabled_tools"] == ["token", "read"]
    if transport == "antigravity_cli" and not native:
        agent = evidence["parsed"]["files"]["agent"]["frontmatter"]
        assert agent["tools"] == (["finish"] if preset == "structured_output" else ["view_file", "write_to_file", "replace_file_content", "finish"])
        assert agent["commandExecutionPolicy"] == "off"


@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli", "antigravity_cli"])
@pytest.mark.parametrize("field", ["model", "effort"])
def test_corrupted_renderer_cannot_rewrite_request_to_make_it_pass(tmp_path, task, monkeypatch, transport, field):
    original = runtime.prepare_call
    renders = []
    def corrupt(*args, **kwargs):
        call = original(*args, **kwargs)
        renders.append(call)
        if transport == "codex_cli" and field == "effort":
            index = next(i for i, item in enumerate(call.argv) if item.startswith("model_reasoning_effort="))
            call.argv[index] = 'model_reasoning_effort="wrong"'
        else:
            flag = "-m" if transport == "codex_cli" else "--" + field
            call.argv[call.argv.index(flag) + 1] = "wrong"
        call.configuration[field] = "wrong"  # Deliberately corrupt the old shared-value record as well.
        return call
    monkeypatch.setattr(runtime, "prepare_call", corrupt)
    executor = ObservingCLI()
    record = invoke(tmp_path, task, transport, executor)
    assert record["status"] == "failed" and record["failure_detail"]["error_type"] == "LaunchConfigurationMismatch"
    assert record["launch"]["check"]["status"] == "mismatch" and not executor.calls
    assert record["launch"]["dispatch"] == "not_called"
    assert record["configuration"][field] == ("test-model" if field == "model" else "low")
    differences = record["launch"]["check"]["differences"]
    assert any(row.get("actual") == "wrong" and row.get("expected") in {"test-model", "low"} for row in differences)
    if transport == "codex_cli":
        assert len(renders) == 2 and record["launch"]["argv"] == renders[-1].argv


@pytest.mark.parametrize("mutation", ["shell", "schema", "agent", "settings", "missing_file", "unknown_flag", "duplicate_override", "stdin"])
def test_native_tool_file_and_parser_mismatches_stop_before_model(tmp_path, task, monkeypatch, mutation):
    transport = "antigravity_cli" if mutation in {"agent", "settings"} else "codex_cli"
    original = runtime.prepare_call
    def corrupt(*args, **kwargs):
        call = original(*args, **kwargs)
        if mutation == "shell":
            index = call.argv.index("features.shell_tool=false")
            call.argv[index] = "features.shell_tool=true"
        elif mutation in {"schema", "missing_file"}:
            path = Path(call.argv[call.argv.index("--output-schema") + 1])
            path.unlink() if mutation == "missing_file" else path.write_text('{"type":"string"}')
        elif mutation == "agent":
            path = kwargs["cwd"] / ".agents/agents/agent-runtime-task.md"
            path.write_text(path.read_text().replace("  - finish", "  - run_command\n  - finish"))
        elif mutation == "settings":
            path = Path(call.argv[call.argv.index("--settings") + 1])
            doc = json.loads(path.read_bytes())
            doc["permissions"]["deny"].remove("command(*)")
            path.write_bytes(json_bytes(doc))
        elif mutation == "unknown_flag":
            call.argv += ["--unknown-runtime-switch"]
        elif mutation == "duplicate_override":
            call.argv += ["-c", "features.shell_tool=true"]
        else:
            call.stdin += "changed"
        return call
    monkeypatch.setattr(runtime, "prepare_call", corrupt)
    executor = ObservingCLI()
    record = invoke(tmp_path, task, transport, executor)
    assert record["status"] == "failed" and not executor.calls
    assert record["failure_detail"]["error_type"] == "LaunchConfigurationMismatch"
    assert record["launch"]["check"]["status"] in {"invalid", "mismatch"}
    assert record["launch"]["check"]["differences"]


def test_mcp_content_is_checkable_but_secrets_never_escape_even_in_differences(tmp_path, task, monkeypatch):
    original = runtime.prepare_call
    task = replace(task, preset="mcp_data", mcp_connections=("selected",))
    monkeypatch.setenv("REQUEST_SECRET", "request-canary")
    connection = {"config": {"command": sys.executable, "args": ["server.py", "--token", "args-canary"],
                            "env": {"TOKEN": "${REQUEST_SECRET}"}}, "environment_keys": ["REQUEST_SECRET"]}
    def corrupt(*args, **kwargs):
        call = original(*args, **kwargs)
        path = Path(call.argv[call.argv.index("--mcp-config") + 1])
        doc = json.loads(path.read_bytes())
        doc["mcpServers"]["selected"]["env"]["TOKEN"] = "wire-canary"
        path.write_bytes(json_bytes(doc))
        return call
    monkeypatch.setattr(runtime, "prepare_call", corrupt)
    executor = ObservingCLI()
    record = invoke(tmp_path, task, "claude_cli", executor, connection=connection)
    assert record["status"] == "failed" and not executor.calls
    text = json_bytes(record).decode()
    assert all(secret not in text for secret in ("request-canary", "wire-canary", "args-canary"))
    mcp = record["launch"]["parsed"]["files"]["mcp"]["mcpServers"]["selected"]
    assert mcp["command"] == sys.executable and mcp["args"][:2] == ["server.py", "--token"]
    assert mcp["env"]["TOKEN"] == mcp["args"][2] == "<redacted>"
    assert record["launch"]["check"]["differences"][0]["actual"] == "<redacted>"


def test_launch_archive_roundtrip_and_old_records_are_not_backfilled(tmp_path, task):
    executor = ObservingCLI()
    record = invoke(tmp_path, task, "claude_cli", executor, request_id="old")
    store = PostgresTestRunArchiveStore(FakeDatabase().connect)
    receipt = save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "receipt.json", store=store)
    assert receipt["archive_status"] == "verified"
    result = read_test_run_archive(tmp_path, receipt, view="launch", store=store)
    assert result["verified"] and result["record_inspection"]["launch"] == record["launch"]
    record.pop("launch")
    for path in (record["record_path"], record["attempt_workspaces"][0]["archive_path"]):
        Path(path).write_bytes(json_bytes(record))
    replay = invoke(tmp_path, task, "claude_cli", executor, request_id="old")
    assert "launch" not in replay and len(executor.calls) == 1
    assert inspect_test_run_record(replay, view="launch")["launch"] is None


def test_schema_boolean_is_not_equal_to_integer_inside_an_enum_list(tmp_path, task, monkeypatch):
    task = replace(task, output_schema={"type": "object", "properties": {"value": {"enum": [1]}},
                                      "required": ["value"], "additionalProperties": False})
    original = runtime.prepare_call
    def corrupt(*args, **kwargs):
        call = original(*args, **kwargs)
        index = call.argv.index("--json-schema") + 1
        schema = json.loads(call.argv[index])
        schema["properties"]["value"]["enum"] = [True]
        call.argv[index] = json.dumps(schema)
        return call
    monkeypatch.setattr(runtime, "prepare_call", corrupt)
    executor = ObservingCLI()
    record = invoke(tmp_path, task, "claude_cli", executor)
    assert record["status"] == "failed" and not executor.calls
    assert record["launch"]["check"]["differences"] == [{"path": "/options/--json-schema/properties/value/enum",
        "kind": "different", "expected": [1], "actual": [True]}]
