from dataclasses import replace
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from agent_runtime import TaskDefinition, register_task, load_task, run_task, task_from_source
from agent_runtime.definitions import json_bytes, read_json, load_selection

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def task():
    return TaskDefinition("summarize", "v1", "Return the requested value.",
        {"type": "object"}, {"type": "object", "properties": {"value": {"type": "string"}}, "required": ["value"], "additionalProperties": False})


class FakeCLI:
    def __init__(self, *, output=None, returncode=0, stop=None):
        self.calls = []
        self.output = {"value": "done"} if output is None else output
        self.returncode = returncode
        self.stop = stop

    def __call__(self, **kw):
        argv = kw["argv"]
        if "--version" in argv:
            raw = b"test-cli 1.0\n"
        elif "mcp" in argv and "list" in argv:
            disabled = any(arg == "mcp_servers.host_unselected.enabled=false" for arg in argv)
            raw = json_bytes([{"name": "host_unselected", "enabled": not disabled}])
        else:
            self.calls.append(kw)
            if self.stop:
                raise self.stop
            if "exec" in argv:
                events = [{"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(self.output)}},
                          {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}}]
            elif "--input-format" in argv:
                model = argv[argv.index("--model") + 1]
                events = [{"event": "init", "init": {"agent": "agent-runtime-task", "model": model}},
                          {"event": "result", "result": {"status": "SUCCESS", "structured_output": self.output, "usage": {"input_tokens": 3}}}]
            else:
                model = argv[argv.index("--model") + 1]
                events = [{"type": "system", "subtype": "init", "model": model},
                          {"type": "result", "subtype": "success", "is_error": False, "structured_output": self.output,
                           "result": json.dumps(self.output), "usage": {"input_tokens": 3, "output_tokens": 2}}]
            raw = b"\xff non-UTF-8 diagnostic\n" + b"\n".join(json_bytes(e) for e in events)
        result = subprocess.CompletedProcess(argv, self.returncode if self.calls else 0, raw.decode("utf-8", errors="replace"), "diagnostic")
        result.stdout_bytes, result.stderr_bytes, result.output_streams_closed = raw, b"diagnostic", True
        return result


def test_definition_version_is_immutable_and_selection_is_exact(tmp_path, task):
    first = register_task(tmp_path, task)
    assert register_task(tmp_path, task) == first
    with pytest.raises(ValueError, match="different content"):
        register_task(tmp_path, replace(task, prompt="Changed"))
    register_task(tmp_path, replace(task, version="v2", prompt="New version"))
    assert load_task(tmp_path, task.task_id).version == "v2"
    assert load_selection(tmp_path, first["selection"]) == task


def test_actual_dev24_definition_reads_without_old_execution_modules(tmp_path):
    target = tmp_path / ".runtime/workflow/single_module/v1.json"
    target.parent.mkdir(parents=True)
    shutil.copyfile(FIXTURES / "definition_dev24.json", target)
    task = load_task(tmp_path, "single_module", "v1")
    assert task.preset == "structured_output" and "Produce the native result" in task.prompt
    assert task.output_schema["required"] == ["value"]
    document = read_json(target)
    document["bundle"]["prompt_bundles"][0]["compiled_static_body"] = "tampered"
    target.write_bytes(json_bytes(document))
    with pytest.raises(ValueError, match="hash"):
        load_task(tmp_path, "single_module", "v1")


def test_v4_authoring_source_still_registers(tmp_path):
    source = FIXTURES / "source_v4/.claude/skills/test-design-authoring/runtime_modules/summarize_note"
    task = task_from_source(source, version="v1", preset="structured_output")
    assert task.task_id == "summarize_note" and "summary" in task.output_schema["properties"]
    register_task(tmp_path, task)
    assert load_task(tmp_path, task.task_id) == task


@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli", "antigravity_cli"])
def test_all_providers_produce_readable_record_and_exact_replay(tmp_path, task, transport):
    cli = FakeCLI()
    options = dict(transport=transport, model="test-model", effort="high", cli_path=sys.executable,
                   request_id="same_request", process_runner=cli)
    first = run_task(tmp_path, task, {"data": "input"}, **options)
    assert first["status"] == "completed", first["failure_detail"]
    assert first["output"] == {"value": "done"}
    assert first["attempt_workspaces"][0]["sealed"]
    assert read_json(first["record_path"]) == first
    log = first["execution_log"]["attempts"][0]["provider_log"]
    assert base64.b64decode(log["raw_streams"]["stdout"]["data"]).startswith(b"\xff")
    assert run_task(tmp_path, task, {"data": "input"}, **options) == first
    assert len(cli.calls) == 1
    with pytest.raises(ValueError, match="different task"):
        run_task(tmp_path, task, {"data": "changed"}, **options)
    assert len(cli.calls) == 1


def test_unknown_outcome_is_not_reexecuted(tmp_path, task):
    cli = FakeCLI()
    record = run_task(tmp_path, task, {}, request_id="unknown", cli_path=sys.executable, process_runner=cli)
    record["status"] = "running"
    Path(record["record_path"]).write_bytes(json_bytes(record))
    with pytest.raises(RuntimeError, match="unknown outcome"):
        run_task(tmp_path, task, {}, request_id="unknown", cli_path=sys.executable, process_runner=cli)
    assert len(cli.calls) == 1


def test_schema_failure_keeps_actual_output_streams(tmp_path, task):
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI(output={"wrong": True}))
    assert record["status"] == "failed" and record["output"] is None
    assert record["execution_log"]["attempts"][0]["provider_log"]["raw_streams"]
    assert record["process"]["stop_confirmed"] is True


@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_native_project_keeps_project_and_skills(tmp_path, task, transport):
    project = tmp_path / "business project"
    project.mkdir()
    (project / "AGENTS.md").write_text("Business instructions")
    cli = FakeCLI()
    result = run_task(tmp_path / "host", replace(task, preset="code_change"), {}, transport=transport,
        model="test-model", effort="high", project_directory=project, native_project=True,
        codex_execution_mode="host" if transport == "codex_cli" else None, cli_path=sys.executable, process_runner=cli)
    assert result["status"] == "completed", result["failure_detail"]
    argv = cli.calls[0]["argv"]
    assert "--safe-mode" not in argv and "project_doc_max_bytes=0" not in argv
    if transport == "claude_cli":
        assert "Bash" in argv[argv.index("--tools") + 1].split(",")
    assert (project / "AGENTS.md").read_text() == "Business instructions"
    assert result["configuration"]["filesystem_scope"] == "task_directed"


def test_materials_accept_unicode_and_spaces_but_not_stream_names(tmp_path, task):
    material = tmp_path / "input"
    material.mkdir()
    (material / "中文 report.txt").write_text("material", encoding="utf-8")
    cli = FakeCLI()
    record = run_task(tmp_path / "host", replace(task, preset="file_review"), {}, material_root=material,
                      materials=None, cli_path=sys.executable, process_runner=cli)
    assert record["status"] == "completed", record["failure_detail"]
    folder = Path(record["attempt_workspaces"][0]["workspace_path"])
    assert (folder / "materials/中文 report.txt").read_text(encoding="utf-8") == "material"


def test_core_does_not_import_retired_models_in_new_process():
    script = "import agent_runtime;from agent_runtime import run_task,load_task;import sys;print('\\n'.join(sys.modules))"
    result = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, check=True,
                            env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")})
    assert not any(name in result.stdout for name in ("agent_runtime.contracts", "agent_runtime.ledger", "agent_runtime.durability", "agent_runtime.execution"))
