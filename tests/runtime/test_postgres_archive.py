"""Optional real PostgreSQL checks; the harness supplies an isolated test server."""
import base64
import json
import os
from pathlib import Path
import sys
import uuid

import pytest

from agent_runtime import PostgresTestRunArchiveStore, run_archive_ddl, run_task, save_test_run_archive, read_test_run_archive
from agent_runtime.legacy import load_postgres_task
from test_runtime import FakeCLI, task, FIXTURES

pytestmark = pytest.mark.skipif(not os.environ.get("AGENT_RUNTIME_TEST_DATABASE_URL"), reason="isolated PostgreSQL not configured")


@pytest.fixture
def database():
    import psycopg
    url = os.environ["AGENT_RUNTIME_TEST_DATABASE_URL"]
    schema = "rewrite_test_" + uuid.uuid4().hex[:16]
    with psycopg.connect(url) as connection:
        for statement in run_archive_ddl(schema):
            connection.execute(statement)
    try:
        yield url, schema, PostgresTestRunArchiveStore.from_dsn(url, schema=schema)
    finally:
        with psycopg.connect(url) as connection:
            connection.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli", "antigravity_cli"])
def test_new_run_archives_and_reads_back_from_postgres(tmp_path, task, database, transport):
    _, _, store = database
    record = run_task(tmp_path, task, {}, transport=transport, model="test-model", effort="low", cli_path=sys.executable, process_runner=FakeCLI())
    receipt = save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "receipt.json", store=store)
    assert receipt["archive_status"] == "verified", receipt
    reopened = PostgresTestRunArchiveStore.from_dsn(database[0], schema=database[1])
    restored = read_test_run_archive(tmp_path, receipt, view="output", store=reopened)
    assert restored["record_inspection"]["output"] == record["output"]
    assert restored["record_inspection"]["execution_parameter_sources"] == record["execution_parameter_sources"]
    assert restored["record_inspection"]["run_timeout_seconds"] == record["run_timeout_seconds"]
    assert restored["record_inspection"]["configuration"] == record["configuration"]
    assert restored["record_inspection"]["identity"]["input_sha256"] == record["input_sha256"]
    if transport == "codex_cli":
        assert restored["record_inspection"]["configuration"]["shell_tool"] is False
    tools = read_test_run_archive(tmp_path, receipt, view="tools", store=reopened)
    assert tools["record_inspection"]["tools"] == record["tool_trace"]
    assert tools["record_inspection"]["tools"]["schema_version"] == "runtime_tool_trace_v2"
    assert tools["verified"] and tools["record_inspection"]["tools"]["summary"]["total_calls"] == 0
    launch = read_test_run_archive(tmp_path, receipt, view="launch", store=reopened)
    assert launch["verified"] and launch["record_inspection"]["launch"] == record["launch"]


def test_dev24_archive_manifest_and_content_roundtrip_in_postgres(tmp_path, database):
    fixture = json.loads((FIXTURES / "archive_dev24.json").read_text(encoding="utf-8"))
    archive = fixture["archive"]
    bodies = {path: base64.b64decode(row["body_base64"]) for path, row in archive["contents"].items()}
    store = database[2]
    store.write_archive(archive_id=archive["archive_id"], run_status=archive["run_status"],
        workflow_execution_id=archive["workflow_execution_id"], manifest_json=archive["manifest_json"], contents=bodies)
    receipt = dict(fixture["receipt"])
    restored = read_test_run_archive(tmp_path, receipt, view="output", store=store)
    assert restored["verified"] and restored["record_inspection"]["output"]["verdict"] == "passed"


def test_legacy_postgres_definition_is_read_without_old_registry(tmp_path, database):
    import psycopg
    doc = json.loads((FIXTURES / "definition_dev24.json").read_text())
    families = {"modules": "runtime_module_release", "workflows": "workflow_release", "schema_assets": "schema_asset_release",
                "prompt_bundles": "prompt_bundle_release", "execution_profiles": "execution_profile_release"}
    with psycopg.connect(database[0]) as connection:
        for family, table in families.items():
            connection.execute(f"CREATE TABLE {database[1]}.{table} (payload JSONB NOT NULL)")
            for row in doc["bundle"][family]:
                connection.execute(f"INSERT INTO {database[1]}.{table} VALUES (%s::jsonb)", (json.dumps(row),))
    task = load_postgres_task(tmp_path, {"workflow_release_ref": doc["release_ref"], "workflow_release_sha256": doc["release_sha256"]},
        database_url_env="AGENT_RUNTIME_TEST_DATABASE_URL", schema=database[1])
    assert task.task_id == doc["subject_id"] and "Produce the native result" in task.prompt
