import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from agent_runtime import cli, extract_tool_trace, list_local_runs, run_task, runtime
from agent_runtime.definitions import json_bytes, read_json
from agent_runtime.invocation.invocation_workspace_preparation import _observe_attempt_lease
from test_runtime import task, FakeCLI


def test_listing_is_read_only_and_filters_newest_records(tmp_path, task, capsys):
    absent = tmp_path / "absent"
    assert list_local_runs(absent)["runs"] == [] and not absent.exists()
    not_root = tmp_path / "file.txt"
    not_root.write_text("not a project directory")
    with pytest.raises(OSError):
        list_local_runs(not_root)
    for name in ("a", "b"):
        record = run_task(tmp_path, replace(task, task_id=name), {}, cli_path=sys.executable, process_runner=FakeCLI())
    damaged = tmp_path / ".runtime/runs/run_broken/record.json"
    damaged.parent.mkdir()
    damaged.write_text("{broken")
    before = {p: p.read_bytes() for p in (tmp_path / ".runtime/runs").glob("*/record.json")}
    result = list_local_runs(tmp_path, task_id="b", limit=1)
    assert result["matched"] == 1 and result["runs"][0]["run_id"] == record["run_id"]
    assert result["runs"][0]["live_state"] == "terminal"
    assert len(result["unreadable"]) == 1
    assert cli.inspect_main(["--list", "--root", str(tmp_path), "--limit", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["has_more"] is True
    assert before == {p: p.read_bytes() for p in before}
    with pytest.raises(ValueError, match="max_records"):
        list_local_runs(tmp_path, max_records=1)
    with pytest.raises(RuntimeError, match="max_bytes"):
        list_local_runs(tmp_path, max_bytes=10)


def test_legacy_nonterminal_is_unknown_without_probing(tmp_path, task, monkeypatch):
    import agent_runtime.invocation.invocation_workspace_preparation as workspace
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    record.pop("lease_scope")
    record["status"] = "running"
    Path(record["record_path"]).write_bytes(json_bytes(record))
    monkeypatch.setattr(workspace, "_observe_attempt_lease", lambda path: pytest.fail("legacy lease was probed"))
    row = list_local_runs(tmp_path)["runs"][0]
    assert row["live_state"] == "unknown" and row["observation_reason"] == "legacy_or_unknown_lease_scope"


def test_record_publication_and_sealing_share_one_lease(tmp_path, task, monkeypatch):
    write = runtime.atomic_write
    states = []

    def inspect_write(path, body):
        if path.name == "record.json":
            record = json.loads(body)
            workspace = Path(record["attempt_workspaces"][0]["workspace_path"])
            assert _observe_attempt_lease(workspace) == ("held", None)
            states.append((record["status"], record["attempt_workspaces"][0]["sealed"]))
        return write(path, body)

    monkeypatch.setattr(runtime, "atomic_write", inspect_write)
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    assert states[0] == ("running", False) and states[-1] == ("completed", True)
    assert all(status == "running" for status, _ in states[:-1])
    workspace = Path(record["attempt_workspaces"][0]["workspace_path"])
    lease = workspace.parent / ".agent_runtime_attempt_leases" / (workspace.name + ".lock")
    before = lease.read_bytes(), lease.stat().st_mtime_ns
    assert _observe_attempt_lease(workspace) == ("available", None)
    assert (lease.read_bytes(), lease.stat().st_mtime_ns) == before


def test_concurrent_readers_do_not_interrupt_a_run_or_final_publication(tmp_path, task):
    class SlowCLI(FakeCLI):
        def __call__(self, **kwargs):
            time.sleep(.08)
            return super().__call__(**kwargs)
    seen = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        run = pool.submit(run_task, tmp_path, task, {}, cli_path=sys.executable, process_runner=SlowCLI())
        while not run.done():
            queries = [pool.submit(list_local_runs, tmp_path) for _ in range(4)]
            for query in queries:
                seen.extend(row["live_state"] for row in query.result()["runs"])
        record = run.result()
    assert record["status"] == "completed" and record["attempt_workspaces"][0]["sealed"]
    # A reader can see the old running snapshot just before final publication.
    assert "lease_held" in seen and set(seen) <= {"lease_held", "terminal", "lease_available_unknown_outcome"}
    assert list_local_runs(tmp_path)["runs"][0]["live_state"] == "terminal"


def test_crashed_lock_owner_is_unknown_outcome_not_a_completed_run(tmp_path, task):
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    record["status"] = "running"
    Path(record["record_path"]).write_bytes(json_bytes(record))
    workspace = record["attempt_workspaces"][0]["workspace_path"]
    ready = tmp_path / "ready"
    script = ("import time;from pathlib import Path;from agent_runtime.invocation.invocation_workspace_preparation import _hold_lease\n"
              f"with _hold_lease(Path({workspace!r})):\n Path({str(ready)!r}).write_text('ready');time.sleep(60)\n")
    environment = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    child = subprocess.Popen([sys.executable, "-B", "-c", script], env=environment)
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        assert ready.exists()
        assert list_local_runs(tmp_path)["runs"][0]["live_state"] == "lease_held"
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)
    deadline = time.monotonic() + 3
    while True:
        row = list_local_runs(tmp_path)["runs"][0]
        if row["live_state"] != "lease_held" or time.monotonic() >= deadline:
            break
        time.sleep(.02)
    assert row["status"] == "running" and row["live_state"] == "lease_available_unknown_outcome"
    assert read_json(record["record_path"])["status"] == "running"


def log_record(provider, events):
    raw = b"\n".join(json_bytes(event) for event in events)
    return {"transport": provider, "execution_log": {"attempts": [{"attempt_id": "attempt_fixture", "provider_log": {
        "transport": provider, "output_streams_closed": True,
        "raw_streams": {"stdout": {"encoding": "base64", "data": base64.b64encode(raw).decode()}}}}]}}


@pytest.mark.parametrize("provider,count", [("claude_cli", 5), ("codex_cli", 3), ("antigravity_cli", 1)])
def test_native_samples_merge_repeated_events_and_leave_absent_exit_codes_unknown(provider, count):
    # Actual native event shapes from command_policy R-07/R-04b; bodies/arguments are synthetic.
    samples = read_json(Path(__file__).parent / "fixtures/native_tool_events.json")
    record = log_record(provider, samples[provider] * 2)
    before = json_bytes(record)
    trace = extract_tool_trace(record)
    assert trace["summary"]["total_calls"] == count
    assert trace["parse_warnings"] == 0 and not trace["truncated"]
    assert json_bytes(record) == before
    if provider != "codex_cli":
        assert all(item["exit_code"] is None for item in trace["calls"])


def test_trace_distinguishes_error_denial_missing_and_partial_evidence():
    events = [{"type": "item.started", "item": {"id": "x", "type": "command_execution"}},
              {"type": "item.completed", "item": {"id": "x", "type": "command_execution", "status": "failed", "exit_code": 7}}]
    trace = extract_tool_trace(log_record("codex_cli", events))
    assert trace["summary"]["error_calls"] == 1 and trace["denied_actions"] == []
    partial = extract_tool_trace(log_record("codex_cli", events), max_events=1)
    assert partial["truncated"] and partial["calls"][0]["is_error"] is None
    assert partial["interpretation_incomplete"]
    assert extract_tool_trace(log_record("codex_cli", events), max_bytes=1)["truncated"]
    missing = extract_tool_trace({"execution_log": {"attempts": [{"provider_log": {"transport": "codex_cli"}}]}})
    assert missing["interpretation_incomplete"] and missing["attempts"][0]["capture"] == "missing"
    denied = extract_tool_trace(log_record("antigravity_cli", [{"event": "result", "result": {
        "denied_actions": [{"action": "command"}, {"action": "command"}]}}]))
    assert denied["summary"]["denied_action_entries"] == 2
    bad = log_record("codex_cli", events)
    bad["execution_log"]["attempts"][0]["provider_log"]["raw_streams"]["stdout"]["data"] = base64.b64encode(b"bad\n[]\n" + b"\n".join(map(json_bytes, events))).decode()
    assert extract_tool_trace(bad)["parse_warnings"] == 2


def test_codex_startup_diagnostic_is_not_a_tool_or_a_denial():
    trace = extract_tool_trace(log_record("codex_cli", [
        {"type": "item.completed", "item": {"id": "item_0", "type": "error", "message": "Under-development features enabled"}},
        {"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": "done"}}]))
    assert trace["parse_warnings"] == 0 and trace["summary"]["total_calls"] == 0
    assert trace["diagnostics"][0]["message"] == "Under-development features enabled"
    assert trace["denied_actions"] == []


def test_tools_view_is_available_through_existing_cli(tmp_path, task, capsys):
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    before = Path(record["record_path"]).read_bytes()
    assert cli.inspect_main(["--record", record["record_path"], "--view", "tools"]) == 0
    assert json.loads(capsys.readouterr().out)["tools"]["summary"]["total_calls"] == 0
    assert Path(record["record_path"]).read_bytes() == before
