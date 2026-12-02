from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
import uuid

import pytest

from agent_runtime import cli, load_selection, PostgresTaskDefinitionStore, task_definition_ddl, postgres_task_selection
from agent_runtime.definitions import json_bytes
from test_runtime import task

pytestmark = pytest.mark.skipif(not os.environ.get("AGENT_RUNTIME_TEST_DATABASE_URL"), reason="isolated PostgreSQL not configured")


@pytest.fixture
def database():
    import psycopg
    dsn = os.environ["AGENT_RUNTIME_TEST_DATABASE_URL"]
    schema = "task_test_" + uuid.uuid4().hex[:16]
    role = "task_app_" + uuid.uuid4().hex[:16]
    with psycopg.connect(dsn) as connection:
        connection.execute(f"CREATE ROLE {role} LOGIN")
        for sql in task_definition_ddl(schema, grant_role=role):
            connection.execute(sql)
    store = PostgresTaskDefinitionStore(lambda: psycopg.connect(dsn, user=role), schema=schema)
    try:
        yield dsn, schema, role, store
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute(f"DROP SCHEMA {schema} CASCADE")
            connection.execute(f"DROP ROLE {role}")


def test_immutable_concurrent_registration_latest_and_minimal_role(database, task):
    import psycopg
    dsn, schema, role, store = database
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(store.register, [task] * 8)) == [task] * 8
    changed = replace(task, prompt="different")
    with pytest.raises(ValueError, match="different content"):
        store.register(changed)
    newer = replace(task, version="v0", prompt="later registration, lower version label")
    store.register(newer)
    store.register(task)
    assert store.load(task.task_id) == newer
    assert store.load(task.task_id, task.version) == task
    with pytest.raises(FileNotFoundError):
        store.load("absent")
    for sql in (f"DELETE FROM {schema}.task_definition", f"UPDATE {schema}.task_definition SET definition_sha256='bad'",
                f"ALTER TABLE {schema}.task_definition ADD COLUMN unwanted TEXT"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with psycopg.connect(dsn, user=role) as connection:
                connection.execute(sql)
    with psycopg.connect(dsn) as connection:
        assert connection.execute(f"SELECT count(*) FROM {schema}.task_definition").fetchone()[0] == 2


def test_competing_different_versions_and_corrupt_content(database, task):
    import psycopg
    dsn, schema, _, store = database
    def register(candidate):
        try:
            store.register(candidate)
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(register, [task, replace(task, prompt="competitor")])) == [False, True]
    selected = store.load(task.task_id)
    with psycopg.connect(dsn) as connection:
        connection.execute(f"UPDATE {schema}.task_definition SET definition_json=%s", (json_bytes(replace(selected, prompt="tampered").as_dict()).decode(),))
    with pytest.raises(ValueError, match="hash mismatch"):
        store.load(task.task_id)


def test_latest_follows_visible_allocation_order_not_commit_order(database, task):
    import psycopg
    dsn, schema, role, store = database
    later = replace(task, version="v2")
    with psycopg.connect(dsn, user=role) as pending:
        pending.execute(f"INSERT INTO {schema}.task_definition "
            "(task_id, task_version, definition_json, definition_sha256) VALUES (%s,%s,%s,%s)",
            (task.task_id, task.version, json_bytes(task.as_dict()).decode(), task.sha256))
        store.register(later)  # Higher allocation is committed while v1 is still uncommitted.
        assert store.load(task.task_id) == later
    assert store.load(task.task_id) == later
    assert store.load(task.task_id, task.version) == task


def test_named_store_cli_selection_is_shared_without_local_mirror(tmp_path, task, database, monkeypatch, capsys):
    from psycopg.conninfo import make_conninfo
    from agent_runtime import runtime
    dsn, schema, role, _ = database
    monkeypatch.setenv("TASK_TEST_DSN", make_conninfo(dsn, user=role))
    roots = [tmp_path / "one", tmp_path / "two"]
    for root in roots:
        (root / ".runtime").mkdir(parents=True)
        (root / ".runtime/config.json").write_bytes(json_bytes({"release_stores": {"aux": {"schema": schema, "database_url_env": "TASK_TEST_DSN"}}}))
    bundle = tmp_path / "task.json"
    bundle.write_bytes(json_bytes(task.as_dict()))
    selection = tmp_path / "selection.json"
    assert cli.registry_main(["register", "--root", str(roots[0]), "--store", "aux", "--bundle", str(bundle), "--selection-out", str(selection)]) == 0
    assert "path" not in json.loads(capsys.readouterr().out)
    assert load_selection(roots[1], selection) == task
    assert cli.registry_main(["select", "--root", str(roots[1]), "--selection", str(selection)]) == 0
    assert json.loads(capsys.readouterr().out)["selection"] == postgres_task_selection("aux", task)
    assert cli.registry_main(["load", "--root", str(roots[1]), "--store", "aux", "--id", task.task_id]) == 0
    assert json.loads(capsys.readouterr().out)["task"] == task.as_dict()
    calls = []
    def run(root, definition, payload, **kwargs):
        calls.append(definition)
        return {"status": "completed"}
    monkeypatch.setattr(runtime, "run_task", run)
    input_path = tmp_path / "input.json"
    input_path.write_text("{}")
    assert cli.run_main(["--root", str(roots[1]), "--task", task.task_id, "--definition-store", "aux", "--input", str(input_path)]) == 0
    capsys.readouterr()
    assert calls == [task]
    assert all(not (root / ".runtime/tasks").exists() for root in roots)
    altered = {**json.loads(selection.read_text()), "definition_sha256": "0" * 64}
    with pytest.raises(ValueError, match="differs"):
        load_selection(roots[1], altered)
