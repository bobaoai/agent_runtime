import base64
import json
from pathlib import Path
import sys

from agent_runtime import (run_task, PostgresTestRunArchiveStore, save_test_run_archive,
                           read_test_run_archive, inspect_test_run_record, cleanup_test_run_archive)
from archive_double import FakeDatabase
from test_runtime import FakeCLI, task, FIXTURES


def test_existing_dev24_local_record_is_readable():
    result = inspect_test_run_record(FIXTURES / "record_dev24.json", view="output")
    assert result["outcome"] == "completed" and result["output"]["verdict"] == "passed"


def test_actual_dev24_archive_is_readable(tmp_path):
    fixture = json.loads((FIXTURES / "archive_dev24.json").read_text(encoding="utf-8"))
    for value in fixture["archive"]["contents"].values():
        value["body"] = base64.b64decode(value.pop("body_base64"))
    class StoredArchive:
        schema = "runtime_archive"
        def write_archive(self, **kwargs):
            raise AssertionError("reading a historical archive must not write")
        def read_archive(self, identity):
            assert identity == fixture["archive"]["archive_id"]
            return fixture["archive"]
    result = read_test_run_archive(tmp_path, fixture["receipt"], view="output", store=StoredArchive())
    assert result["verified"] and result["record_inspection"]["output"]["verdict"] == "passed"


def test_new_run_archives_and_reads_back_without_ledger(tmp_path, task):
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    assert record["status"] == "completed", record["failure_detail"]
    db = FakeDatabase()
    store = PostgresTestRunArchiveStore(db.connect)
    receipt = save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "receipt.json", store=store)
    assert receipt["archive_status"] == "verified", receipt
    result = read_test_run_archive(tmp_path, receipt, view="output", store=store)
    assert result["verified"] and result["record_inspection"]["output"] == {"value": "done"}
    tools = read_test_run_archive(tmp_path, receipt, view="tools", store=store)
    assert tools["record_inspection"]["tools"] == record["tool_trace"]
    assert tools["verified"] and tools["record_inspection"]["tools"]["summary"]["total_calls"] == 0
    assert len(db.connections) >= 3
    cleanup = cleanup_test_run_archive(tmp_path, receipt, query=True, store=store)
    assert cleanup["complete"] is True
