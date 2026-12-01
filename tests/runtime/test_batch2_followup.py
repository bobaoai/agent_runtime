import ctypes
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
from threading import Barrier, Event

import pytest

from agent_runtime import extract_tool_trace, list_local_runs, run_task, runtime
from agent_runtime.definitions import atomic_write, json_bytes, read_json
from agent_runtime.run_records import _load, _read_list_record
from agent_runtime.invocation.invocation_workspace_preparation import _hold_lease, _observe_attempt_lease, AttemptWorkspaceConflictError
from test_inspection import log_record
from test_runtime import task, FakeCLI


@pytest.mark.skipif(os.name != "nt", reason="Windows native file semantics")
def test_atomic_replace_keeps_a_held_reader_on_its_old_snapshot(tmp_path):
    import msvcrt
    from agent_runtime.invocation.invocation_windows_directory_preparation import _create, _close
    target = tmp_path / "文件 (1).json"
    atomic_write(target, b'{"v":1}')
    handle = _create(str(target), 0x80000000, 7, None, 3, 0, None)
    assert handle != ctypes.c_void_p(-1).value
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _close(handle)
        raise
    try:
        atomic_write(target, b'{"v":2}')
        assert os.read(fd, 100) == b'{"v":1}'
        assert _load(target)[0] == {"v": 2}
    finally:
        os.close(fd)


@pytest.mark.skipif(os.name != "nt", reason="Windows native file semantics")
def test_four_readers_and_150_atomic_writes_do_not_block_or_tear(tmp_path):
    target = tmp_path / "record.json"
    atomic_write(target, json_bytes({"v": 0, "payload": "x" * 65536}))
    stop, ready = Event(), Barrier(5)
    def reader():
        count = 0
        ready.wait()
        while not stop.is_set():
            record = json.loads(_read_list_record(target, 100000))
            assert len(record["payload"]) == 65536
            count += 1
        return count
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(reader) for _ in range(4)]
        ready.wait()
        try:
            for number in range(1, 151):
                atomic_write(target, json_bytes({"v": number, "payload": "x" * 65536}))
        finally:
            stop.set()
        assert all(future.result() > 0 for future in futures)
    assert read_json(target)["v"] == 150


@pytest.mark.skipif(os.name != "nt", reason="non-acquiring Windows mandatory-lock observation")
def test_observers_never_hold_a_lease_or_block_200_real_acquisitions(tmp_path):
    workspace = tmp_path / "attempt_test"
    with _hold_lease(workspace):
        assert all(_observe_attempt_lease(workspace)[0] == "held" for _ in range(20))
    path = tmp_path / ".agent_runtime_attempt_leases/attempt_test.lock"
    before = path.read_bytes(), path.stat().st_mtime_ns
    barrier = Barrier(8)
    def observe_many():
        barrier.wait()
        return [_observe_attempt_lease(workspace)[0] for _ in range(100)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = [pool.submit(observe_many) for _ in range(8)]
        assert all(value == "available" for future in results for value in future.result())
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    stop = Event()
    def observe_until_stopped():
        while not stop.is_set():
            assert _observe_attempt_lease(workspace)[0] in {"held", "available"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        readers = [pool.submit(observe_until_stopped) for _ in range(4)]
        try:
            for _ in range(200):
                with _hold_lease(workspace):
                    pass
        finally:
            stop.set()
        for future in readers:
            future.result()


def test_listing_isolates_nonfinite_records_and_does_not_require_config_for_terminal_rows(tmp_path, task):
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    folder = tmp_path / ".runtime/runs"
    for value in ("NaN", "Infinity", "1e999"):
        path = folder / ("run_bad_" + value) / "record.json"
        path.parent.mkdir()
        path.write_text('{"run_id":"' + path.parent.name + '","schema_version":"runtime_run_record_v1","status":"completed","model":' + value + '}')
    (folder / "run_pending").mkdir()
    (tmp_path / ".runtime/config.json").write_text("{broken")
    listing = list_local_runs(tmp_path)
    assert len(listing["runs"]) == 1 and len(listing["unreadable"]) == 3
    assert len(listing["without_record"]) == 1
    record["status"] = "running"
    Path(record["record_path"]).write_bytes(json_bytes(record))
    assert list_local_runs(tmp_path)["runs"][0]["live_state"] == "unknown"


def test_listing_sorts_instants_with_and_without_fractional_seconds(tmp_path):
    for name, timestamp in [("run_a", "2026-12-01T00:00:00Z"), ("run_b", "2026-12-01T00:00:00.100000Z")]:
        path = tmp_path / ".runtime/runs" / name / "record.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(json_bytes({"schema_version": "runtime_run_record_v1", "run_id": name,
                                     "status": "completed", "started_at_utc": timestamp}))
    assert [r["run_id"] for r in list_local_runs(tmp_path)["runs"]] == ["run_b", "run_a"]


def test_seal_conflict_preserves_the_actual_terminal_record(tmp_path, task, monkeypatch):
    def conflict(*args, **kwargs):
        raise AttemptWorkspaceConflictError("seal conflict")
    monkeypatch.setattr(runtime, "_seal_attempt_workspace_locked", conflict)
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    assert record["status"] == "completed" and record["attempt_workspaces"][0]["seal_error"] == "seal conflict"
    assert read_json(record["record_path"]) == record
    assert read_json(record["attempt_workspaces"][0]["archive_path"]) == record


def test_trace_preserves_targets_diagnostics_unknown_calls_and_empty_denials():
    agy = log_record("antigravity_cli", [
        {"step_update": {"step_type": "tool", "step_index": 1, "state": "DONE", "tool_name": "read_file", "tool_info": {"parameters": {"Path": "input.txt"}}}},
        {"event": "result", "result": {"denied_actions": None}}])
    assert extract_tool_trace(agy)["calls"][0]["target_summary"] == "input.txt"
    assert extract_tool_trace(agy)["parse_warnings"] == 0
    assert extract_tool_trace(agy, max_bytes=1)["attempts"][0]["capture"] == "raw_bytes_truncated"
    claude = log_record("claude_cli", [
        {"type": "user", "session_id": "s", "message": {"content": [{"type": "tool_result", "tool_use_id": "orphan", "is_error": False}]}},
        {"type": "result", "permission_denials": None}])
    trace = extract_tool_trace(claude)
    assert trace["interpretation_incomplete"] and trace["parse_warnings"] == 0
    assert trace["calls"][0]["session_id"] == "s"
    codex = log_record("codex_cli", [{"type": "error", "message": "startup"},
        {"type": "turn.failed", "error": {"message": "failure"}},
        *[{"type": "item.completed", "item": {"id": key, "type": "file_change", "changes": [], "status": "completed"}} for key in (1, "1", "", "")]])
    trace = extract_tool_trace(codex)
    assert len(trace["diagnostics"]) == 2 and len(trace["calls"]) == 3
    assert all(row["target_summary"] is None for row in trace["calls"])
