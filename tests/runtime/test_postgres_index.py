from dataclasses import replace
import json
from pathlib import Path
import sys
import uuid

import pytest

from agent_runtime import archive, cli, register_task, run_task, runtime
from test_postgres_archive import database, pytestmark
from test_runtime import task, FakeCLI
from test_archive_cli import configure_archive


def test_archive_catalog_filters_and_deduplicates_before_time_filter(tmp_path, task, database, monkeypatch, capsys):
    import psycopg
    _, schema, store = database
    record = run_task(tmp_path, task, {}, request_id="catalog", cli_path=sys.executable, process_runner=FakeCLI())
    receipts = [archive.save_test_run_archive(tmp_path, record, receipt_out=tmp_path / f"receipt{i}.json", store=store) for i in range(2)]
    assert all(r["archive_status"] == "verified" for r in receipts)
    with psycopg.connect(database[0]) as connection:
        for receipt, when in zip(receipts, ("2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z")):
            connection.execute(f"UPDATE {schema}.run_archive SET archived_at_utc=%s WHERE archive_id=%s", (when, receipt["archive_id"]))
    rows = store.list_archives(task_id=task.task_id, request_id="catalog", model=record["model"], limit=1)
    assert rows["has_more"] and rows["archives"][0]["run_id"] == record["run_id"]
    assert rows["archives"][0]["workflow_execution_id"] is None
    assert rows["archives"][0]["input_tokens"] is None and rows["archives"][0]["output_tokens"] == 2
    assert store.list_archives(task_id="' OR true --")["archives"] == []
    assert len(store.list_archives(run_id=record["run_id"], until="2026-12-02T00:00:00Z")["archives"]) == 1
    assert store.list_archives(latest_per_run=True, until="2026-12-02T00:00:00Z")["archives"] == []
    latest = store.list_archives(latest_per_run=True)["archives"]
    assert len(latest) == 1 and latest[0]["archive_id"] == receipts[1]["archive_id"]
    with psycopg.connect(database[0]) as connection:
        connection.execute(f"UPDATE {schema}.run_archive SET archived_at_utc='2026-12-01T00:00:00Z'")
    assert store.list_archives(latest_per_run=True)["archives"][0]["archive_id"] == max(r["archive_id"] for r in receipts)
    for path in tmp_path.glob("receipt*.json"):
        path.unlink()
    by_id = archive.read_test_run_archive(tmp_path, archive_id=latest[0]["archive_id"], view="output", store=store)
    assert by_id["verified"] and by_id["record_inspection"]["output"] == record["output"]
    monkeypatch.setattr(archive, "open_configured_run_archive", lambda root: store)
    assert archive.main(["list", "--root", str(tmp_path), "--run-id", record["run_id"], "--latest-per-run"]) == 0
    assert len(json.loads(capsys.readouterr().out)["archives"]) == 1
    assert archive.main(["read", "--root", str(tmp_path), "--archive-id", latest[0]["archive_id"], "--view", "tools"]) == 0
    assert json.loads(capsys.readouterr().out)["verified"]


def test_old_schema_remains_readable_and_owner_upgrade_is_idempotent(tmp_path, task, database):
    import psycopg
    _, schema, store = database
    record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    receipt = archive.save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "old.json", store=store)
    with psycopg.connect(database[0]) as connection:
        for name in archive._INDEX_COLUMNS:
            connection.execute(f"ALTER TABLE {schema}.run_archive DROP COLUMN {name}")
    assert archive.read_test_run_archive(tmp_path, archive_id=receipt["archive_id"], store=store)["verified"]
    with pytest.raises(archive.RunArchiveSchemaUpgradeRequired):
        store.list_archives()
    failed = archive.save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "failed.json", store=store)
    assert failed["archive_status"] == "write_failed"
    assert failed["error"]["error_type"] == "RunArchiveSchemaUpgradeRequired"
    for _ in range(2):
        with psycopg.connect(database[0]) as connection:
            for statement in archive.run_archive_upgrade_ddl(schema):
                connection.execute(statement)
    old = store.list_archives()["archives"]
    assert len(old) == 1 and old[0]["run_id"] is None and old[0]["task_id"] is None
    saved = archive.save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "new.json", store=store)
    assert saved["archive_status"] == "verified"
    assert len(store.list_archives(latest_per_run=True)["archives"]) == 2  # unknown old identity is not guessed
    with psycopg.connect(database[0]) as connection:
        connection.execute(f"ALTER TABLE {schema}.run_archive ALTER COLUMN model TYPE INTEGER USING NULL")
    with pytest.raises(psycopg.errors.RaiseException, match="incompatible"):
        with psycopg.connect(database[0]) as connection:
            for statement in archive.run_archive_upgrade_ddl(schema):
                connection.execute(statement)


def test_app_role_needs_only_select_insert_and_list_does_not_read_blobs(tmp_path, task, database):
    import psycopg
    _, schema, _ = database
    role = "archive_app_" + uuid.uuid4().hex[:12]
    with psycopg.connect(database[0]) as connection:
        connection.execute(f"CREATE ROLE {role} LOGIN")
        connection.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
        connection.execute(f"GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA {schema} TO {role}")
    try:
        store = archive.PostgresTestRunArchiveStore(lambda: psycopg.connect(database[0], user=role), schema=schema)
        record = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
        receipt = archive.save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "receipt.json", store=store)
        assert receipt["archive_status"] == "verified" and len(store.list_archives()["archives"]) == 1
        for sql in (f"DELETE FROM {schema}.run_archive", f"UPDATE {schema}.run_archive SET run_status='failed'",
                    archive.run_archive_upgrade_ddl(schema)[0]):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                with psycopg.connect(database[0], user=role) as connection:
                    connection.execute(sql)
        with psycopg.connect(database[0]) as connection:
            connection.execute(f"REVOKE SELECT ON {schema}.archive_content FROM {role}")
        assert store.list_archives()["archives"][0]["archive_id"] == receipt["archive_id"]
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            store.read_archive(receipt["archive_id"])
    finally:
        with psycopg.connect(database[0]) as connection:
            connection.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {role}")
            connection.execute(f"REVOKE ALL ON SCHEMA {schema} FROM {role}")
            connection.execute(f"DROP ROLE {role}")


def test_failed_run_still_gets_an_index_and_invalid_queries_do_not_write(tmp_path, task, database):
    store = database[2]
    record = run_task(tmp_path, replace(task, task_id="failed_task"), {}, cli_path=sys.executable,
                      process_runner=FakeCLI(output={"wrong": True}))
    receipt = archive.save_test_run_archive(tmp_path, record, receipt_out=tmp_path / "failed.json", store=store)
    assert receipt["archive_status"] == "verified"
    assert store.list_archives(status="failed")["archives"][0]["task_id"] == "failed_task"
    for options in ({"limit": 0}, {"since": "2026-12-01"},
                    {"since": "2026-12-02T00:00:00Z", "until": "2026-12-01T00:00:00Z"}):
        with pytest.raises(ValueError):
            store.list_archives(**options)
    assert len(store.list_archives()["archives"]) == 1


def test_cli_real_pg_readback_failure_recovers_without_reexecution(tmp_path, task, database, monkeypatch, capsys):
    import psycopg
    _, schema, _ = database
    role = "archive_recovery_" + uuid.uuid4().hex[:12]
    with psycopg.connect(database[0]) as connection:
        connection.execute(f"CREATE ROLE {role} LOGIN")
        connection.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
        connection.execute(f"GRANT SELECT, INSERT ON {schema}.run_archive TO {role}")
        connection.execute(f"GRANT INSERT ON {schema}.archive_content TO {role}")
    try:
        store = archive.PostgresTestRunArchiveStore(lambda: psycopg.connect(database[0], user=role), schema=schema)
        monkeypatch.setattr(archive, "open_configured_run_archive", lambda root: store)
        native, execute = FakeCLI(), runtime.run_task
        monkeypatch.setattr(runtime, "run_task", lambda *a, **kw: execute(*a, **kw, process_runner=native))
        register_task(tmp_path, task)
        configure_archive(tmp_path)
        payload = tmp_path / "input.json"
        payload.write_text("{}")
        args = ["--root", str(tmp_path), "--task", task.task_id, "--input", str(payload),
                "--cli-path", sys.executable, "--request-id", "recovery", "--archive", "--archive-cleanup"]
        assert cli.run_main(args) == 1
        result = json.loads(capsys.readouterr().out)
        assert result["run"]["status"] == "completed" and result["archive"]["archive_status"] == "readback_failed"
        assert result["cleanup"] is None and len(native.calls) == 1
        workspace = Path(result["run"]["attempt_workspaces"][0]["workspace_path"])
        assert workspace.exists()
        with psycopg.connect(database[0]) as connection:
            connection.execute(f"GRANT SELECT ON {schema}.archive_content TO {role}")
        assert archive.main(["read", "--root", str(tmp_path), "--receipt", result["receipt_path"]]) == 0
        assert json.loads(capsys.readouterr().out)["verified"]
        assert len(native.calls) == 1 and len(store.list_archives()["archives"]) == 1
        assert archive.main(["cleanup", "--root", str(tmp_path), "--archive-id", result["archive"]["archive_id"]]) == 0
        assert json.loads(capsys.readouterr().out)["complete"] and not workspace.exists()
        assert Path(result["run"]["record_path"]).is_file()
    finally:
        with psycopg.connect(database[0]) as connection:
            connection.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schema} FROM {role}")
            connection.execute(f"REVOKE ALL ON SCHEMA {schema} FROM {role}")
            connection.execute(f"DROP ROLE {role}")


def test_upgrade_is_atomic_even_under_autocommit_with_incompatible_existing_column(database, monkeypatch):
    import psycopg
    _, schema, _ = database
    with psycopg.connect(database[0], autocommit=True) as connection:
        for name in archive._INDEX_COLUMNS:
            if name != "model":
                connection.execute(f"ALTER TABLE {schema}.run_archive DROP COLUMN {name}")
        connection.execute(f"ALTER TABLE {schema}.run_archive ALTER COLUMN model TYPE INTEGER USING NULL")
        with pytest.raises(psycopg.errors.RaiseException, match="incompatible"):
            for statement in archive.run_archive_upgrade_ddl(schema):
                connection.execute(statement)
        names = {row[0] for row in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='run_archive'", (schema,))}
        assert set(archive._INDEX_COLUMNS) & names == {"model"}
        connection.execute(f"ALTER TABLE {schema}.run_archive ALTER COLUMN model TYPE TEXT USING NULL")
        monkeypatch.setattr(archive, "_query_indexes", lambda schema: ("RAISE EXCEPTION 'after_alter'",))
        with pytest.raises(psycopg.errors.RaiseException, match="after_alter"):
            for statement in archive.run_archive_upgrade_ddl(schema):
                connection.execute(statement)
        names = {row[0] for row in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name='run_archive'", (schema,))}
        assert set(archive._INDEX_COLUMNS) & names == {"model"}
