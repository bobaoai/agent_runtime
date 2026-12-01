from dataclasses import replace
import hashlib
import os
from pathlib import Path
import sys

import pytest

from agent_runtime import archive, cli, inspect_test_run_record, run_task
from agent_runtime.deliverables import _source_file
from archive_double import FakeDatabase
from test_runtime import task, FakeCLI


def execute(tmp_path, task, **options):
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return run_task(tmp_path / "host", replace(task, preset="code_change"), {}, project_directory=project,
                    cli_path=sys.executable, process_runner=options.pop("process_runner", FakeCLI()), **options)


def test_capture_context_replay_and_verified_archive_restore(tmp_path, task):
    project = tmp_path / "project"
    project.mkdir()
    (project / "out").mkdir()
    source = project / "out/结果 (1).txt"
    body = "original 结果".encode()
    source.write_bytes(body)
    options = dict(request_id="capture", deliverables=("out/结果 (1).txt",),
                   context_refs={"business_schema": "fixture", "git_dirty": False})
    record = execute(tmp_path, task, **options)
    assert record["status"] == "completed"
    assert record["execution_host"]["python_executable"] == sys.executable
    assert record["context_refs"] == options["context_refs"]
    row = record["deliverables"][0]
    assert row["status"] == "captured" and row["sha256"] == hashlib.sha256(body).hexdigest()
    attempt = Path(record["attempt_workspaces"][0]["workspace_path"])
    assert (attempt / row["snapshot_path"]).read_bytes() == body
    source.write_bytes(b"later project version")
    assert execute(tmp_path, task, **options) == record  # never recaptures on replay
    with pytest.raises(ValueError, match="different"):
        execute(tmp_path, task, **{**options, "context_refs": {"business_schema": "changed"}})
    with pytest.raises(ValueError, match="different"):
        execute(tmp_path, task, **{**options, "deliverables": ("other.txt",)})
    db = FakeDatabase()
    store = archive.PostgresTestRunArchiveStore(db.connect)
    receipt = archive.save_test_run_archive(tmp_path / "host", record["record_path"], receipt_out=tmp_path / "receipt.json", store=store)
    assert receipt["archive_status"] == "verified"
    assert archive.cleanup_test_run_archive(tmp_path / "host", receipt, store=store)["complete"]
    restored = archive.read_test_run_archive(tmp_path / "host", receipt, extract_to=tmp_path / "restored", store=store)
    assert restored["record_inspection"]["deliverables"] == record["deliverables"]
    assert restored["record_inspection"]["context_refs"] == options["context_refs"]
    assert (tmp_path / "restored/attempts" / record["attempt_id"] / row["snapshot_path"]).read_bytes() == body
    assert source.read_bytes() == b"later project version"


@pytest.mark.parametrize("names", [("../escape",), ("C:/escape",), ("a", "A"), ("a", "a/b"), ("a:stream",)])
def test_invalid_declarations_fail_before_provider(tmp_path, task, names):
    runner = FakeCLI()
    with pytest.raises(ValueError):
        execute(tmp_path, task, deliverables=names, process_runner=runner)
    assert not runner.calls and not (tmp_path / "host/.runtime/runs").exists()


def test_missing_and_oversized_outputs_do_not_rewrite_model_result_or_allow_cleanup(tmp_path, task):
    project = tmp_path / "project"
    project.mkdir()
    (project / "large.txt").write_bytes(b"12345")
    record = execute(tmp_path, task, deliverables=("missing.txt", "large.txt"), max_deliverable_bytes=4)
    assert record["status"] == "completed" and record["output"] == {"value": "done"}
    assert [row["status"] for row in record["deliverables"]] == ["missing", "too_large"]
    assert all(row["snapshot_path"] is None for row in record["deliverables"])
    assert cli._perform(lambda: record) == 1
    store = archive.PostgresTestRunArchiveStore(FakeDatabase().connect)
    receipt = archive.save_test_run_archive(tmp_path / "host", record, receipt_out=tmp_path / "receipt.json", store=store)
    assert receipt["archive_status"] == "verified"
    cleanup = archive.cleanup_test_run_archive(tmp_path / "host", receipt, store=store)
    assert not cleanup["complete"] and "deliverable_capture_incomplete" in cleanup["attempts"][0]["retained_reasons"]


def test_total_limit_and_tampered_snapshot_are_visible(tmp_path, task):
    project = tmp_path / "project"
    project.mkdir()
    for name in ("one", "two"):
        (project / name).write_bytes(b"123")
    record = execute(tmp_path, task, deliverables=("one", "two"), max_deliverable_total_bytes=5)
    assert [r["status"] for r in record["deliverables"]] == ["captured", "too_large"]
    attempt = Path(record["attempt_workspaces"][0]["workspace_path"])
    (attempt / record["deliverables"][0]["snapshot_path"]).write_bytes(b"modified")
    db = FakeDatabase()
    with pytest.raises(ValueError, match="missing or changed"):
        archive.save_test_run_archive(tmp_path / "host", record, receipt_out=tmp_path / "receipt.json",
                                     store=archive.PostgresTestRunArchiveStore(db.connect))
    assert not db.archives


def test_cancelled_or_unconfirmed_runs_do_not_copy_files(tmp_path, task):
    project = tmp_path / "project"
    project.mkdir()
    (project / "report").write_bytes(b"original")
    for exception, status in ((KeyboardInterrupt(), "cancelled"), (RuntimeError("unknown stop"), "failed")):
        record = execute(tmp_path, task, deliverables=("report",), process_runner=FakeCLI(stop=exception))
        assert record["status"] == status
        assert record["deliverables"][0]["status"] == "not_captured"
    record = execute(tmp_path, task, deliverables=("report",), cancel_requested=lambda: True)
    assert record["status"] == "completed" and record["deliverables"][0]["status"] == "cancelled"
    assert cli._perform(lambda: record) == 130


@pytest.mark.skipif(os.name != "nt", reason="native Windows handles/junctions")
def test_snapshot_rejects_junction_and_holds_source_against_replacement(tmp_path, task):
    import _winapi
    project, outside = tmp_path / "project", tmp_path / "outside"
    project.mkdir(); outside.mkdir()
    (outside / "secret").write_bytes(b"not selected")
    link = project / "escape"
    _winapi.CreateJunction(str(outside), str(link))
    try:
        record = execute(tmp_path, task, deliverables=("escape/secret",))
        assert record["deliverables"][0]["status"] == "capture_failed"
    finally:
        os.rmdir(link)
    folder = project / "out"
    folder.mkdir()
    (folder / "report").write_bytes(b"stable")
    with _source_file(project, ["out", "report"]) as source:
        with pytest.raises(OSError):
            os.rename(folder, project / "moved")
        with pytest.raises(OSError):
            (folder / "report").write_bytes(b"changed")
        assert source.read() == b"stable"


def test_context_validation_and_old_record_inspection(tmp_path, task):
    with pytest.raises(ValueError, match="credential"):
        execute(tmp_path, task, context_refs={"password": "not for recording"})
    with pytest.raises(ValueError, match="scalars"):
        execute(tmp_path, task, context_refs={"nested": {"value": 1}})
    old = {"status": "completed", "persistence": "local", "attempt_workspaces": []}
    view = inspect_test_run_record(old)
    assert view["execution_host"] is None and view["context_refs"] is None and view["deliverables"] == []
