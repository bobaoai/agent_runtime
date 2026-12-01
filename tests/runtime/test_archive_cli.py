import json
from pathlib import Path
import sys

import pytest

from agent_runtime import archive, cli, register_task, runtime
from agent_runtime.definitions import read_json
from archive_double import FakeDatabase
from test_runtime import FakeCLI, task


@pytest.mark.parametrize("mode", ["success", "write_failed", "readback_failed", "binding_error", "cancelled"])
def test_run_archive_keeps_run_facts_and_recovers_without_a_model(tmp_path, task, monkeypatch, capsys, mode):
    register_task(tmp_path, task)
    payload = tmp_path / "input.json"
    payload.write_text("{}")
    native, execute = FakeCLI(), runtime.run_task
    monkeypatch.setattr(runtime, "run_task", lambda *a, **kw: execute(*a, **kw, process_runner=native))
    db = FakeDatabase()
    store = archive.PostgresTestRunArchiveStore(db.connect)
    if mode == "write_failed":
        db.fail_insert = "synthetic storage failure"
    if mode == "readback_failed":
        db.corrupt = "record/execution_record.json"
    def open_store(*args):
        if mode == "binding_error":
            raise OSError("storage unavailable")
        if mode == "cancelled":
            raise KeyboardInterrupt()
        return store
    monkeypatch.setattr(archive, "_store_for", open_store)
    args = ["--root", str(tmp_path), "--task", task.task_id, "--input", str(payload),
            "--cli-path", sys.executable, "--request-id", "once", "--archive"]
    code = cli.run_main(args)
    result = json.loads(capsys.readouterr().out)
    assert code == (0 if mode == "success" else 130 if mode == "cancelled" else 1)
    assert result["run"]["status"] == "completed" and len(native.calls) == 1
    assert read_json(result["run"]["record_path"]) == result["run"]
    assert result["archive"]["archive_status"] == ("verified" if mode == "success" else
        "unknown" if mode in {"binding_error", "cancelled"} else mode)
    assert all("agent-runtime-test-run" not in item["command"] for item in result["recovery"])
    if mode == "readback_failed":
        archive_id = result["archive"]["archive_id"]
        db.corrupt = None
        restored = archive.read_test_run_archive(tmp_path, result["receipt_path"], store=store)
        assert restored["verified"] and restored["archive_id"] == archive_id and len(db.archives) == 1
        assert len(native.calls) == 1
    if mode == "success":
        before = Path(result["run"]["record_path"]).read_bytes()
        assert cli.run_main(args + ["--archive-cleanup"]) == 0
        repeated = json.loads(capsys.readouterr().out)
        assert len(native.calls) == 1 and repeated["cleanup"]["complete"]
        assert Path(result["run"]["record_path"]).read_bytes() == before


def test_read_by_id_verifies_and_cleanup_still_checks_root(tmp_path, task):
    record = runtime.run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    db = FakeDatabase()
    store = archive.PostgresTestRunArchiveStore(db.connect)
    receipt = archive.save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "receipt.json", store=store)
    (tmp_path / "receipt.json").unlink()
    restored = archive.read_test_run_archive(tmp_path, archive_id=receipt["archive_id"], store=store)
    assert restored["verified"] and restored["reference_kind"] == "archive_id"
    assert archive.cleanup_test_run_archive(tmp_path, archive_id=receipt["archive_id"], query=True, store=store)["complete"]
    with pytest.raises(ValueError, match="saved for root"):
        archive.cleanup_test_run_archive(tmp_path / "other", archive_id=receipt["archive_id"], store=store)
    db.corrupt = "record/execution_record.json"
    with pytest.raises(archive.RunArchiveVerificationError):
        archive.read_test_run_archive(tmp_path, archive_id=receipt["archive_id"], store=store)
    assert not archive.cleanup_test_run_archive(tmp_path, archive_id=receipt["archive_id"], store=store)["complete"]


def test_archive_option_errors_are_rejected_before_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "run_task", lambda *a, **kw: pytest.fail("unexpected execution"))
    for flags in (["--archive-cleanup"], ["--archive-receipt-out", str(tmp_path / "out.json")],
                  ["--archive", "--record-out", str(tmp_path / "same.json"), "--archive-receipt-out", str(tmp_path / "same.json")]):
        with pytest.raises(SystemExit) as error:
            cli.run_main(["--root", str(tmp_path), "--task", "missing", "--input", "missing.json", *flags])
        assert error.value.code == 2
