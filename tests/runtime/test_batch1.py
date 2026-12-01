"""Installed smoke and CLI progress behavior, independent of real model availability."""
import json
import os
import sys
from threading import Event
from types import SimpleNamespace

import pytest

from agent_runtime import cli, register_task, runtime, setup
from agent_runtime.invocation.invocation_process_execution import CliProgressChannel, run_cli_process
from test_runtime import task
from test_setup_cli import _fake_cli, _CLAUDE_READY


@pytest.mark.parametrize("outcome,exit_code", [("match", 0), ("mismatch", 1), ("failed", 1), ("cancelled", 130)])
def test_smoke_is_one_explicit_call_and_preserves_run_outcome(tmp_path, monkeypatch, capsys, outcome, exit_code):
    program = _fake_cli(tmp_path / "tools", "claude", _CLAUDE_READY)
    calls = []

    def run(root, definition, payload, **options):
        calls.append((definition, payload, options))
        return {"status": outcome if outcome in {"failed", "cancelled"} else "completed",
                "output": {"nonce": "wrong"} if outcome == "mismatch" else payload,
                "run_id": "run_test", "record_path": str(root / "record.json"),
                "failure_detail": {"error_type": outcome} if outcome in {"failed", "cancelled"} else None}

    monkeypatch.setattr(runtime, "run_task", run)
    root = tmp_path / "project"
    code = setup.main(["--root", str(root), "--provider", "claude", "--claude-path", str(program),
                       "--smoke", "--model", "test-model", "--effort", "low", "--run-timeout-seconds", "17"])
    report = json.loads(capsys.readouterr().out)
    assert code == exit_code
    assert len(calls) == 1
    definition, payload, options = calls[0]
    assert definition.preset == "structured_output" and not definition.mcp_connections
    assert len(payload["nonce"]) == 32
    assert options == dict(transport="claude_cli", cli_path=str(program), model="test-model", effort="low", timeout=17)
    assert report["smoke"]["status"] == ("passed" if outcome == "match" else "failed")
    if outcome == "mismatch":
        assert report["smoke"]["run_status"] == "completed"
        assert report["smoke"]["failure_detail"]["error_type"] == "SmokeOutputMismatch"
    assert not (root / ".runtime/tasks").exists()


@pytest.mark.parametrize("extra", [["--smoke"], ["--model", "test"],
    ["--smoke", "--provider", "both", "--model", "test", "--effort", "low"],
    ["--smoke", "--model", "test", "--effort", "low", "--run-timeout-seconds", "0"]])
def test_invalid_smoke_options_fail_before_setup(tmp_path, extra):
    root = tmp_path / "absent"
    with pytest.raises(SystemExit) as error:
        setup.main(["--root", str(root), "--provider", "claude", *extra])
    assert error.value.code == 2 and not root.exists()


def test_smoke_does_not_run_after_incomplete_preparation(tmp_path, monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        raise AssertionError("model was called")
    monkeypatch.setattr(runtime, "run_task", unexpected)
    code = setup.main(["--root", str(tmp_path / "root"), "--provider", "claude",
        "--claude-path", str(tmp_path / "missing.exe"), "--smoke", "--model", "test", "--effort", "low"])
    report = json.loads(capsys.readouterr().out)
    assert code == 1 and report["smoke"] == {"status": "not_run", "reason": "preparation_incomplete"}


def test_cli_progress_is_throttled_stderr_and_never_echoes_event_text(tmp_path, task, monkeypatch, capsys):
    register_task(tmp_path, task)
    payload = tmp_path / "input.json"
    payload.write_text("{}")

    def run(*args, progress_observer=None, **kwargs):
        assert callable(progress_observer)
        for elapsed, trigger in [(0, "process_started"), (0.1, "event_received"), (1.1, "heartbeat"), (1.2, "process_finished")]:
            progress_observer(SimpleNamespace(update_trigger=trigger, process_id=12, elapsed_seconds=elapsed,
                stdout_byte_count=100, stderr_byte_count=2, process_running=trigger != "process_finished",
                current_cli_event="SECRET TOOL PARAMETERS"))
        return {"status": "completed", "output": {"value": "done"}}

    monkeypatch.setattr(runtime, "run_task", run)
    assert cli.run_main(["--root", str(tmp_path), "--task", task.task_id, "--input", str(payload), "--progress"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "completed"
    assert len(captured.err.splitlines()) == 3
    assert "pid=12" in captured.err and "state=stopped" in captured.err
    assert "SECRET" not in captured.err


def test_failed_progress_sink_does_not_change_native_capture(tmp_path, monkeypatch):
    observed = Event()
    class BrokenStderr:
        def write(self, text):
            observed.set()
            raise OSError("display disconnected")
        def flush(self):
            raise OSError("display disconnected")
    monkeypatch.setattr(sys, "stderr", BrokenStderr())
    channel = CliProgressChannel(cli._progress_printer())
    result = run_cli_process(argv=[sys.executable, "-c", "import time; print('captured'); time.sleep(.3)"],
        prompt="", cwd=tmp_path, environment=dict(os.environ), timeout_seconds=10,
        progress_channel=channel, contain_process_tree=True)
    assert result.returncode == 0 and b"captured" in result.stdout_bytes
    assert observed.wait(1)
