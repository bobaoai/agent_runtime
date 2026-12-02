"""Compare recorded controls with the arguments handed to the process boundary."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
import tomllib

import pytest

from agent_runtime import inspect_test_run_record, run_task
from agent_runtime.definitions import json_bytes
from test_runtime import task, FakeCLI


def native_value(document, dotted_key):
    for key in dotted_key.split("."):
        document = document[key]
    return document


def standalone_flags(argv):
    with_value = {"--mcp-config", "--model", "--effort", "--permission-mode", "--output-format",
                  "--tools", "--settings", "--json-schema", "--add-dir", "--input-format", "--agent"}
    flags, i = [], 1
    while i < len(argv):
        key = argv[i]
        i += 1
        if key in with_value:
            i += 1
        elif key == "--allowedTools":
            while i < len(argv) and not argv[i].startswith("--"):
                i += 1
        else:
            assert key.startswith("-"), f"unaccounted native argument: {key}"
            flags.append(key)
    return flags


@pytest.mark.parametrize("preset,mode,native,returncode,expected_shell", [
    ("structured_output", "host", False, 0, False),
    ("structured_output", "configured", False, 0, False),
    ("file_review", "host", False, 0, True),
    ("file_review", "configured", False, 0, True),
    ("code_change", "host", False, 7, True),
    ("code_change", "host", True, 0, True),
])
def test_codex_record_covers_every_non_mcp_override(tmp_path, task, preset, mode, native, returncode, expected_shell):
    project = tmp_path / "project"
    project.mkdir()
    executor = FakeCLI(returncode=returncode)
    payload = {"question": "工具记录", "number": 3}
    record = run_task(tmp_path / "host", replace(task, preset=preset), payload,
        transport="codex_cli", model="test-model", effort="low", timeout=87,
        project_directory=project if preset == "code_change" else None,
        native_project=native, codex_execution_mode=mode, cli_path=sys.executable, process_runner=executor)
    assert record["status"] == ("failed" if returncode else "completed")
    actual = executor.calls[0]
    argv, recorded = actual["argv"], record["configuration"]
    overrides = [argv[index + 1] for index, arg in enumerate(argv) if arg == "-c"]
    native_settings = tomllib.loads("\n".join(overrides))
    # If a future Runtime-owned override is emitted but omitted from the record, this fails.
    assert {item.split("=", 1)[0] for item in overrides if not item.startswith("mcp_servers.")} == set(recorded["settings"])
    for key, value in recorded["settings"].items():
        assert native_value(native_settings, key) == value
    assert native_settings["features"]["shell_tool"] is recorded["shell_tool"] is expected_shell
    assert native_settings["approval_policy"] == "never" and native_settings["web_search"] == "disabled"
    assert recorded["cli_program"] == argv[0]
    assert recorded["sandbox_mode"] == (argv[argv.index("-s") + 1] if "-s" in argv else None)
    assert {arg for arg in argv if arg.startswith("--") and arg != "--output-schema"} == set(recorded["cli_flags"])
    if native:
        assert "project_doc_max_bytes" not in recorded["settings"]
    elif preset == "file_review" and mode == "configured":
        assert recorded["settings"]["default_permissions"] == "agent_runtime"
        assert recorded["settings"]["permissions.agent_runtime.filesystem"][str(actual["cwd"])] == "write"
    actual_input = actual["prompt"].split("\n\n## Task input\n", 1)[1].encode()
    assert json.loads(actual_input) == payload
    assert record["input_sha256"] == hashlib.sha256(actual_input).hexdigest()
    assert inspect_test_run_record(record["record_path"])["configuration"] == recorded
    assert inspect_test_run_record(record["record_path"])["identity"]["input_sha256"] == record["input_sha256"]


@pytest.mark.parametrize("transport,native,output_mode", [
    ("claude_cli", False, "native_structured_output"), ("claude_cli", True, "native_structured_output"),
    ("claude_cli", False, "prompt_only_json"),
    ("antigravity_cli", False, "native_structured_output"), ("antigravity_cli", True, "native_structured_output")])
def test_other_providers_record_native_policy_without_inventing_codex_switch(tmp_path, task, transport, native, output_mode):
    project = tmp_path / "project"
    project.mkdir()
    class CapturingCLI(FakeCLI):
        def __call__(self, **kwargs):
            argv = kwargs["argv"]
            if "--input-format" in argv:
                self.settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_bytes())
            return super().__call__(**kwargs)
    executor = CapturingCLI()
    record = run_task(tmp_path / "host", replace(task, preset="code_change" if native else "file_review", output_mode=output_mode), {},
        transport=transport, model="test-model", effort="low", cli_path=sys.executable,
        project_directory=project if native else None, native_project=native, process_runner=executor)
    assert record["status"] == "completed", record["failure_detail"]
    argv, recorded = executor.calls[0]["argv"], record["configuration"]
    assert recorded["cli_program"] == argv[0] and recorded["output_mode"] == output_mode
    assert ("--json-schema" in argv) == (output_mode == "native_structured_output")
    assert "shell_tool" not in recorded  # A native command permission is not a Codex feature switch.
    assert set(standalone_flags(argv)) == set(recorded["cli_flags"])
    assert ("--disable-slash-commands" in recorded["cli_flags"]) == (not native)
    if transport == "claude_cli":
        assert recorded["permission_mode"] == argv[argv.index("--permission-mode") + 1]
        assert recorded["tools"] == argv[argv.index("--tools") + 1].split(",")
        assert recorded["allowed_tools"] == argv[argv.index("--allowedTools") + 1:argv.index("--settings")]
        assert recorded["settings"] == json.loads(argv[argv.index("--settings") + 1])
    else:
        assert recorded["settings"] == executor.settings
        assert recorded["agent"] == (argv[argv.index("--agent") + 1] if "--agent" in argv else None)
        assert "command(*)" in recorded["settings"]["permissions"]["deny"]


def test_old_codex_record_replay_does_not_infer_tool_controls(tmp_path, task):
    executor = FakeCLI()
    args = dict(transport="codex_cli", model="test-model", effort="low", request_id="old",
                cli_path=sys.executable, process_runner=executor)
    record = run_task(tmp_path, task, {}, **args)
    record.pop("input_sha256")
    for key in ("shell_tool", "settings", "sandbox_mode", "cli_program", "cli_flags", "output_mode"):
        record["configuration"].pop(key)
    record["runtime_version"] = "0.3.0.dev2"
    for path in (record["record_path"], record["attempt_workspaces"][0]["archive_path"]):
        Path(path).write_bytes(json_bytes(record))
    assert run_task(tmp_path, task, {}, **args) == record
    assert len(executor.calls) == 1
    inspected = inspect_test_run_record(record["record_path"])
    assert "shell_tool" not in inspected["configuration"] and inspected["identity"]["input_sha256"] is None
