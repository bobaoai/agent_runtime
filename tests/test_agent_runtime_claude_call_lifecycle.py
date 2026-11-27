"""What a Claude call leaves behind and when it stops: temporary folder, owned work and the Attempt deadline.

Each case runs Runtime's own process runner and host operations. Only the Provider
program is a named substitute: a stdlib script started exactly as Runtime starts the
Claude CLI. Its main call does what the observed real cases did: run pytest whose
fixture creates a Git repository under tmp_path (read-only Git objects in the call's
temporary folder), or run a long foreground command through a shell the way Claude's
Shell tool does. The deadline cases use the existing kernel entry without a live
RunBudget, the one the default Test Run does not cover. No model, login or network.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import uuid

import psutil
import pytest

from agent_runtime import prepare_local_workflow_module, run_local_workflow_test
from agent_runtime.execution import execution_local_invocation as local
from agent_runtime.execution.execution_run_budget import RunBudget
from agent_runtime.invocation import invocation_codex_module_invocation as codex
from agent_runtime.invocation.invocation_claude_cli_execution import ClaudeAdapter
from agent_runtime.testing import conformance_pattern_examples as examples
from test_agent_runtime_claude_native_tools import SYNTHETIC_CLAUDE_HELP, _scripted_cli
from test_agent_runtime_execution_parameters import _module_root

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="native Windows process and file control")
pytestmark = pytest.mark.fake_run
MODEL = "claude-opus-5-5"

# Preflight answers, then one main call chosen by the config's mode. The main call writes its
# facts before it acts, so a stopped call still reports what it started.
_CLAUDE = r'''
import json, os, shutil, stat, subprocess, sys, time
config = json.load(open(CONFIG, encoding="utf-8"))
args = sys.argv[1:]
if args in (["--version"], ["--help"]):
    time.sleep(config.get("preflight_seconds", 0))
    print("2.1.999 (stand-in)" if args == ["--version"] else HELP)
    sys.exit(0)
sys.stdin.buffer.read()
facts = {"pid": os.getpid(), "temp": os.environ["TEMP"]}
def save():
    with open(config["facts"], "w", encoding="utf-8") as stream:
        json.dump(facts, stream)
mode = config["mode"]
save()
if mode == "git_pytest":
    python = shutil.which("python", path=os.environ["PATH"])
    run = subprocess.run([python, "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_repository.py"],
                         capture_output=True, text=True, cwd=config["test_project"], stdin=subprocess.DEVNULL,
                         timeout=120)
    facts["pytest"] = [run.returncode, run.stdout[-300:] + run.stderr[-300:]]
    facts["read_only_git_objects"] = [os.path.join(folder, name)
        for folder, _, names in os.walk(os.environ["TEMP"]) for name in names
        if os.sep + "objects" + os.sep in os.path.join(folder, name)
        and not os.stat(os.path.join(folder, name)).st_mode & stat.S_IWRITE]
    save()
elif mode == "foreground_worker":
    # A shell runs the command in the foreground and waits, as Claude's Shell tool does.
    subprocess.run([sys.executable, "-c", "import subprocess, sys; subprocess.run(sys.argv[1:])",
                    sys.executable, config["worker"], config["record"]], stdin=subprocess.DEVNULL)
elif mode == "sleep":
    time.sleep(config["sleep_seconds"])
facts["finished"] = True
save()
model = args[args.index("--model") + 1]
for event in ({"type": "system", "subtype": "init", "model": model, "permissionMode": "dontAsk", "tools": [],
               "skills": [], "plugins": [], "slash_commands": [], "mcp_servers": []},
              {"type": "result", "subtype": "success", "is_error": False, "structured_output": config["output"],
               "result": json.dumps(config["output"]),
               "modelUsage": {model: {"canonicalModel": model, "outputTokens": 3}},
               "usage": {"input_tokens": 7, "output_tokens": 3, "cache_read_input_tokens": 0,
                         "cache_creation_input_tokens": 0}}):
    print(json.dumps(event), flush=True)
'''

# The long command: records its PID, keeps a file in the call's temporary folder open (as the
# observed Shell task output did) and writes a heartbeat until it is stopped.
_WORKER = r'''
import os, sys, tempfile, time
from pathlib import Path
record = Path(sys.argv[1])
held = open(os.path.join(tempfile.gettempdir(), "task.output"), "w")
(record / "worker.pid").write_text(str(os.getpid()))
step = 0
while step < 1200:
    (record / "heartbeat").write_text(str(step))
    held.write("."); held.flush()
    step += 1
    time.sleep(0.1)
'''

_GIT_TEST = '''import subprocess


def test_repository_fixture(tmp_path):
    subprocess.run(["git", "-c", "init.defaultBranch=main", "init", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / "sample.txt").write_text("fixture data\\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "sample.txt"], check=True, capture_output=True)
    listed = subprocess.run(["git", "-C", str(tmp_path), "ls-files"], check=True, capture_output=True, text=True)
    assert listed.stdout.strip() == "sample.txt"
'''


@pytest.fixture
def short_root():
    """Windows keeps 260-character paths here; pytest's tmp_path is too deep for nested Attempt folders."""
    root = Path(tempfile.gettempdir()) / f"ar life {uuid.uuid4().hex[:6]}"
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _stand_in(tmp_path, monkeypatch, **config):
    config = {"facts": str(tmp_path / "facts.json"), "record": str(tmp_path / "record"), **config}
    (tmp_path / "record").mkdir(exist_ok=True)
    (tmp_path / "worker.py").write_text(_WORKER, encoding="utf-8")
    config.setdefault("worker", str(tmp_path / "worker.py"))
    (tmp_path / "stand_in.json").write_text(json.dumps(config), encoding="utf-8")
    header = f"CONFIG = {str(tmp_path / 'stand_in.json')!r}\nHELP = {SYNTHETIC_CLAUDE_HELP!r}\n"
    return _scripted_cli(tmp_path / "bin" / "claude", header + _CLAUDE, monkeypatch)


def _facts(tmp_path):
    return json.loads((tmp_path / "facts.json").read_text(encoding="utf-8"))


def _native_project_call(tmp_path, short_root, monkeypatch, mode, **arguments):
    """One native_project Claude call of the shipped code_change pattern through the public Test Run."""
    manifest = examples.prepare_pattern_example(short_root / "runs", "code_change", "claude_cli")
    test_project = tmp_path / "git_project"
    test_project.mkdir()
    (test_project / "test_repository.py").write_text(_GIT_TEST, encoding="utf-8")
    output = {"changed_files": ["pricing.py"], "check_command": "stand-in", "passed": True}
    program = _stand_in(tmp_path, monkeypatch, mode=mode, output=output, test_project=str(test_project))
    return run_local_workflow_test(
        Path(manifest["host_root"]), selection=Path(manifest["selection_path"]),
        input_payload=json.loads(Path(manifest["input_path"]).read_text(encoding="utf-8")),
        transport_kind="claude_cli", cli_path=program, project_directory=Path(manifest["project_directory"]),
        native_project=True, **arguments)


@WINDOWS
@pytest.mark.skipif(shutil.which("git") is None, reason="unverified: Git is not on PATH")
def test_read_only_git_objects_in_the_call_temporary_folder_keep_the_successful_result(
        tmp_path, short_root, monkeypatch):
    record = _native_project_call(tmp_path, short_root, monkeypatch, "git_pytest")
    facts = _facts(tmp_path)
    assert facts["pytest"][0] == 0, facts["pytest"]
    # The case observed with real Claude: pytest's tmp_path Git repository leaves read-only objects
    # in the call's own temporary folder, which previously turned the success into cleanup_failed.
    assert facts["read_only_git_objects"] and Path(facts["temp"]).name.startswith("crt-")
    assert record["status"] == "completed", record.get("failure_detail")
    assert record["output"] == {"changed_files": ["pricing.py"], "check_command": "stand-in", "passed": True}
    assert not Path(facts["temp"]).exists()


@WINDOWS
def test_cancellation_stops_the_foreground_command_the_call_started(tmp_path, short_root, monkeypatch):
    heartbeat, observed = tmp_path / "record" / "heartbeat", {}

    def cancel_requested():
        try:
            running = int(heartbeat.read_text()) >= 3
        except (OSError, ValueError):
            return False
        if running and "worker" not in observed:
            pid = int((tmp_path / "record" / "worker.pid").read_text())
            observed["worker"] = psutil.Process(pid)  # Identity held while it runs.
        return running

    try:
        record = _native_project_call(tmp_path, short_root, monkeypatch, "foreground_worker",
                                      user_cancel_requested=cancel_requested)
        worker = observed["worker"]
        assert record["status"] == "cancelled"
        detail = record["failure_detail"]
        assert detail["failure_code"] == "claude_cli_interrupted" and detail["provider_error_message"] is None
        # The command Claude's shell was running is stopped with the call, not left running.
        assert not worker.is_running()
        before = heartbeat.read_text()
        time.sleep(0.5)
        assert heartbeat.read_text() == before
        # Its open file no longer holds the call's temporary folder.
        assert not Path(_facts(tmp_path)["temp"]).exists()
    finally:
        worker = observed.get("worker")
        if worker is not None and worker.is_running():
            worker.kill()


def _tool_free_call(tmp_path, monkeypatch, *, timeout_seconds, run_budget=None, **behavior):
    """One tool-free Claude Attempt through the existing kernel entry, with or without a live budget."""
    root = _module_root(tmp_path)
    saved, variant = prepare_local_workflow_module(root, "summarize_note", transport_kind="claude_cli",
        model_id=MODEL, reasoning_profile="xhigh", run_timeout_seconds=timeout_seconds)
    program = _stand_in(tmp_path, monkeypatch, output={"summary": "done"}, **behavior)
    artifacts, ledger = local.InMemoryCellArtifactStore(), local.InMemoryModuleExecutionLedger()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    adapter = ClaudeAdapter(release_registry=saved.registry, artifact_host=artifacts, workspace_root=workspace,
                            cli_path=program)
    started = time.monotonic()
    _, record = local._run_prepared_workflow_node(
        registry=saved.registry, workflow=saved.release, selection=variant, input_payload={},
        idempotency_key="deadline-" + uuid.uuid4().hex, artifact_host=artifacts, ledger=ledger,
        workspace_root=workspace, adapter=adapter, run_budget=run_budget)
    return record, time.monotonic() - started


@WINDOWS
def test_without_a_run_budget_the_call_stops_at_the_attempt_deadline(tmp_path, monkeypatch):
    # Preflight uses part of the Attempt's 4 s; the main call would finish after the deadline.
    record, elapsed = _tool_free_call(tmp_path, monkeypatch, timeout_seconds=4, preflight_seconds=1,
                                      mode="sleep", sleep_seconds=3)
    assert record["status"] == "failed"
    detail = record["failure_detail"]
    # Stopped by the runner at the Attempt's own deadline: an ordinary, retryable Provider timeout,
    # not a finished answer discarded afterwards as provider_completed_after_deadline.
    assert detail["failure_code"] == "claude_cli_timeout" and detail["retryable"] is True
    assert 3.5 < elapsed < 6.5
    time.sleep(2.5)  # Past the moment the stopped call would have finished and saved its facts.
    assert "finished" not in _facts(tmp_path)


@WINDOWS
def test_preflight_shares_the_attempt_deadline(tmp_path, monkeypatch):
    record, elapsed = _tool_free_call(tmp_path, monkeypatch, timeout_seconds=3, preflight_seconds=10, mode="sleep",
                                      sleep_seconds=0)
    detail = record["failure_detail"]
    assert record["status"] == "failed" and not (tmp_path / "facts.json").exists()  # Main call never started.
    assert detail["failure_code"] == "claude_cli_timeout" and detail["retryable"] is True
    assert elapsed < 6.5


@WINDOWS
@pytest.mark.parametrize("budget_seconds", [60, 2])
def test_live_budget_keeps_its_own_meaning_beside_the_attempt_deadline(tmp_path, monkeypatch, budget_seconds):
    budget = RunBudget(budget_seconds, started=time.monotonic())
    try:
        record, elapsed = _tool_free_call(tmp_path, monkeypatch, timeout_seconds=4, run_budget=budget,
                                          preflight_seconds=1, mode="sleep", sleep_seconds=3)
    finally:
        budget.close()
    detail = record["failure_detail"]
    assert record["status"] == "failed" and detail["failure_code"] == "claude_cli_timeout"
    if budget_seconds == 60:
        # The earlier Attempt deadline stops the call; it is still an ordinary retryable Attempt timeout.
        assert detail["retryable"] is True and 3.5 < elapsed < 6.5
    else:
        # The enclosing budget ends first: the whole run's time is spent, so no retry.
        assert detail["retryable"] is False and elapsed < 4.5


@WINDOWS
def test_completed_call_inside_the_attempt_deadline_is_unchanged(tmp_path, monkeypatch):
    record, _ = _tool_free_call(tmp_path, monkeypatch, timeout_seconds=30, mode="sleep", sleep_seconds=0)
    assert record["status"] == "completed", record.get("failure_detail")
    assert record["output"] == {"summary": "done"}


def _codex_executor(tmp_path, monkeypatch, invoker=None):
    root = _module_root(tmp_path)
    saved, variant = prepare_local_workflow_module(root, "summarize_note", transport_kind="codex_cli",
        model_id="gpt-5.5", reasoning_profile="high", run_timeout_seconds=30)
    program = _scripted_cli(tmp_path / "bin" / "codex", "print('codex-cli 0.0.0 (stand-in)')\n", monkeypatch)
    artifacts, ledger = local.InMemoryCellArtifactStore(), local.InMemoryModuleExecutionLedger()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    options = {} if invoker is None else {"invoker": invoker}
    adapter = codex.CodexCliModuleExecutor(release_registry=saved.registry, artifact_host=artifacts,
                                           workspace_root=workspace, codex_bin=str(program), **options)
    return dict(registry=saved.registry, workflow=saved.release, selection=variant, input_payload={},
                idempotency_key="codex-" + uuid.uuid4().hex, artifact_host=artifacts, ledger=ledger,
                workspace_root=workspace, adapter=adapter)


@WINDOWS
def test_codex_default_runner_receives_the_attempt_deadline_without_a_budget(tmp_path, monkeypatch):
    seen = []

    def recording_runner(**fields):
        seen.append((time.monotonic(), fields.get("deadline_monotonic")))
        raise OSError("stand-in stops after the version probe")

    monkeypatch.setattr(codex, "run_cli_process", recording_runner)
    _, record = local._run_prepared_workflow_node(**_codex_executor(tmp_path, monkeypatch))
    assert record["status"] == "failed" and len(seen) == 1
    called_at, deadline = seen[0]
    assert deadline is not None and 28 < deadline - called_at <= 30  # Attempt start + Profile timeout.


@WINDOWS
def test_existing_codex_invoker_without_deadline_parameter_still_runs_without_a_budget(tmp_path, monkeypatch):
    calls = []

    def existing_invoker(*, argv, prompt, cwd, timeout_seconds, environment, launch_guard=None,
                         cancel_requested=None, user_cancel_requested=None):
        calls.append(timeout_seconds)
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps({"summary": "ok"})}}
        usage = {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}}
        return codex.CodexCliInvocationResult(0, json.dumps(event) + "\n" + json.dumps(usage), "")

    _, record = local._run_prepared_workflow_node(**_codex_executor(tmp_path, monkeypatch, existing_invoker))
    assert record["status"] == "completed", record.get("failure_detail")
    assert calls == [30] and record["output"] == {"summary": "ok"}
