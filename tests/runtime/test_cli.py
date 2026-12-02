import json
from pathlib import Path
import sys

import pytest

from agent_runtime import cli, runtime, register_task
from agent_runtime.definitions import read_json
from agent_runtime.invocation.invocation_workspace_preparation import lease_attempt_workspace, AttemptWorkspaceConflictError, _hold_lease
from test_runtime import task, FakeCLI, FIXTURES


def test_register_select_run_and_inspect_common_cli(tmp_path, capsys, monkeypatch):
    source = FIXTURES / "source_v4/.claude/skills/test-design-authoring/runtime_modules/summarize_note"
    selection = tmp_path / "selection.json"
    assert cli.registry_main(["register-module", "--root", str(tmp_path), "--source", str(source),
        "--version", "v1", "--preset", "structured_output", "--selection-out", str(selection)]) == 0
    registered = json.loads(capsys.readouterr().out)
    assert registered["selection"] == read_json(selection)
    assert cli.registry_main(["load", "--root", str(tmp_path), "--selection", str(selection)]) == 0
    assert json.loads(capsys.readouterr().out)["task"]["task_id"] == "summarize_note"
    run = runtime.run_task
    native = FakeCLI(output={"summary": "done"})
    monkeypatch.setattr(runtime, "run_task", lambda *a, **kw: run(*a, **kw, process_runner=native))
    input_path, output_path = tmp_path / "input.json", tmp_path / "run.json"
    input_path.write_text('{}')
    assert cli.run_main(["--root", str(tmp_path), "--selection", str(selection), "--input", str(input_path),
        "--cli", sys.executable, "--record-out", str(output_path)]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record == read_json(output_path)
    assert cli.inspect_main(["--test-run-record", str(output_path), "--view", "output"]) == 0
    assert json.loads(capsys.readouterr().out)["output"] == {"summary": "done"}
    assert len(native.calls) == 1


@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_new_provider_entry_holds_workspace_lease_until_cleanup(tmp_path, task, transport):
    from dataclasses import replace
    class InspectingCLI(FakeCLI):
        def __call__(self, **kw):
            if "--version" not in kw["argv"] and "list" not in kw["argv"]:
                with pytest.raises(AttemptWorkspaceConflictError):
                    with lease_attempt_workspace(kw["cwd"].parent):
                        raise AssertionError("provider entered without its workspace lease")
            return super().__call__(**kw)
    record = runtime.run_task(tmp_path, replace(task, preset="file_review"), {}, transport=transport,
        model="test-model", effort="high", cli_path=sys.executable, process_runner=InspectingCLI())
    assert record["status"] == "completed", record["failure_detail"]
    with _hold_lease(Path(record["attempt_workspaces"][0]["workspace_path"])):
        pass


def test_parameter_files_do_not_supply_a_model_from_another_provider(tmp_path):
    folder = tmp_path / ".runtime/execution_parameters"
    folder.mkdir(parents=True)
    (folder / "workspace.json").write_text(json.dumps({"schema_version": "runtime_execution_parameters_v2",
        "transport_kind": "claude_cli", "model_id": "claude-model", "reasoning_profile": "high"}))
    with pytest.raises(ValueError, match="different configured transport"):
        runtime.execution_options(tmp_path, "task", transport="codex_cli")


def test_bad_input_does_not_start_provider(tmp_path, task):
    from dataclasses import replace
    native = FakeCLI()
    task = replace(task, input_schema={"type": "object", "required": ["required_input"]})
    with pytest.raises(Exception):
        runtime.run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=native)
    assert not native.calls and not (tmp_path / ".runtime").exists()


def test_codex_cli_uses_host_permissions_without_an_extra_flag(tmp_path, task, capsys, monkeypatch):
    register_task(tmp_path, task)
    payload = tmp_path / "input.json"
    payload.write_text("{}")
    native, run = FakeCLI(), runtime.run_task
    monkeypatch.setattr(runtime, "run_task", lambda *args, **kwargs: run(*args, **kwargs, process_runner=native))
    assert cli.run_main(["--root", str(tmp_path), "--task", task.task_id, "--input", str(payload),
                         "--transport", "codex_cli", "--model", "test-model", "--effort", "low", "--cli", sys.executable]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["configuration"]["sandbox_enabled"] is False
    argv = native.calls[0]["argv"]
    assert argv[argv.index("-s") + 1] == "danger-full-access"
