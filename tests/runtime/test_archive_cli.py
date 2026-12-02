import json
from pathlib import Path
import sys

import pytest

from agent_runtime import archive, cli, register_task, runtime
from agent_runtime.definitions import read_json, json_bytes
from archive_double import FakeDatabase
from test_runtime import FakeCLI, task


def configure_archive(root):
    path = root / ".runtime/config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json_bytes({"run_archive": {"host": "localhost", "port": 5432, "database": "test",
        "user": "test", "schema": "runtime_archive", "password_credential": "runtime.test"}}))


@pytest.mark.parametrize("mode", ["success", "write_failed", "readback_failed", "binding_error", "cancelled", "run_cancelled", "run_failed"])
def test_run_archive_keeps_run_facts_and_recovers_without_a_model(tmp_path, task, monkeypatch, capsys, mode):
    register_task(tmp_path, task)
    configure_archive(tmp_path)
    payload = tmp_path / "input.json"
    payload.write_text("{}")
    native = FakeCLI(stop=KeyboardInterrupt()) if mode == "run_cancelled" else FakeCLI(output={"wrong": True}) if mode == "run_failed" else FakeCLI()
    execute = runtime.run_task
    monkeypatch.setattr(runtime, "run_task", lambda *a, **kw: execute(*a, **kw, process_runner=native))
    db = FakeDatabase()
    store = archive.PostgresTestRunArchiveStore(db.connect)
    if mode == "write_failed":
        db.fail_insert = "synthetic storage failure"
    if mode == "readback_failed":
        db.corrupt = "record/execution_record.json"
    def open_store(*args):
        assert mode != "run_cancelled", "cancelled runs must not open storage"
        if mode == "binding_error":
            raise OSError("storage unavailable")
        if mode == "cancelled":
            raise KeyboardInterrupt()
        return store
    monkeypatch.setattr(archive, "_store_for", open_store)
    args = ["--root", str(tmp_path), "--task", task.task_id, "--input", str(payload),
            "--cli-path", sys.executable, "--request-id", "once", "--archive"]
    code = cli.run_main(args + (["--archive-cleanup"] if mode == "run_cancelled" else []))
    result = json.loads(capsys.readouterr().out)
    assert code == (0 if mode == "success" else 130 if mode in {"cancelled", "run_cancelled"} else 1)
    assert result["run"]["status"] == ("cancelled" if mode == "run_cancelled" else "failed" if mode == "run_failed" else "completed")
    assert len(native.calls) == 1
    assert read_json(result["run"]["record_path"]) == result["run"]
    assert result["archive"]["archive_status"] == ("verified" if mode in {"success", "run_failed"} else
        "not_run" if mode == "run_cancelled" else "unknown" if mode in {"binding_error", "cancelled"} else mode)
    if mode in {"binding_error", "cancelled", "run_cancelled"}:
        assert result["receipt_path"] is None and result["cleanup"] is None
        assert Path(result["run"]["attempt_workspaces"][0]["workspace_path"]).exists()
        assert any(" save " in item["command"] for item in result["recovery"])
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
    cleanup = archive.cleanup_test_run_archive(tmp_path, archive_id=receipt["archive_id"], query=True, store=store)
    assert cleanup["complete"] and cleanup["reference_kind"] == "archive_id"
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


def test_missing_archive_binding_does_not_call_model(tmp_path, task, monkeypatch, capsys):
    register_task(tmp_path, task)
    payload = tmp_path / "input.json"
    payload.write_text("{}")
    monkeypatch.setattr(runtime, "run_task", lambda *a, **kw: pytest.fail("model called without configuration"))
    assert cli.run_main(["--root", str(tmp_path), "--task", task.task_id, "--input", str(payload), "--archive"]) == 1
    assert "run_archive binding" in capsys.readouterr().err
    assert not (tmp_path / ".runtime/runs").exists()


@pytest.mark.parametrize("command", [
    ["list", "--since", "2026-12-02T00:00:00Z", "--until", "2026-12-01T00:00:00Z"],
    ["read", "--archive-id", "invalid"], ["cleanup", "--archive-id", "invalid"]])
def test_archive_usage_errors_precede_any_binding_access(tmp_path, monkeypatch, command):
    monkeypatch.setattr(archive, "open_configured_run_archive", lambda *a: pytest.fail("binding accessed"))
    with pytest.raises(SystemExit) as error:
        archive.main([*command, "--root", str(tmp_path)])
    assert error.value.code == 2


def test_list_accepts_a_read_only_store_and_rejects_one_without_list(tmp_path):
    from types import SimpleNamespace
    store = SimpleNamespace(list_archives=lambda **filters: {"archives": [], "filters": filters})
    assert archive.list_test_run_archives(tmp_path, store=store, task_id="task")["filters"] == {"task_id": "task"}
    with pytest.raises(ValueError, match="list_archives"):
        archive.list_test_run_archives(tmp_path, store=object())
