"""Real CLI tests R-13 (PostgreSQL archive roundtrip + cleanup) and R-14 (dev24 legacy definition execution)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import uuid

import pytest

from agent_runtime import (
    PostgresTestRunArchiveStore,
    TaskDefinition,
    cleanup_test_run_archive,
    inspect_test_run_record,
    load_task,
    read_test_run_archive,
    run_archive_ddl,
    run_task,
    save_test_run_archive,
)
from agent_runtime.legacy import load_postgres_task
from helpers import REPO_ROOT, RealProviderConfig, assert_completed_record, fresh_nonce

_DEV24_FIXTURE = REPO_ROOT / "tests" / "runtime" / "fixtures" / "definition_dev24.json"


def _require_psycopg():
    if importlib.util.find_spec("psycopg") is None:
        pytest.skip("unverified: 'psycopg' package is not installed in this Python environment")
    import psycopg
    return psycopg


@pytest.mark.real_full
def test_r13_real_run_postgres_archive_restore_and_cleanup(
    tmp_path: Path,
    any_primary_provider: RealProviderConfig,
    isolated_pg_url: str,
    evidence_recorder,
) -> None:
    """R-13: Real file_review run -> inspect files -> PG archive save -> fresh restore -> cleanup -> post-cleanup read."""
    psycopg = _require_psycopg()
    cfg = any_primary_provider
    root = tmp_path / "host"
    material_root = tmp_path / "materials_src"
    material_root.mkdir()

    nonce = fresh_nonce("arch")
    source_bytes = f"ARCHIVE_SOURCE_NONCE={nonce}\n".encode("utf-8")
    (material_root / "source.txt").write_bytes(source_bytes)

    task = TaskDefinition(
        task_id="real_archive_roundtrip",
        version="v1",
        prompt=(
            "1. Read `source.txt` inside `materials_directory` to get the ARCHIVE_SOURCE_NONCE value.\n"
            "2. Write ONLY that exact plain-text nonce string to `archive_note.txt` inside `working_directory`.\n"
            "3. Set structured output field `archived_nonce` to that exact plain-text nonce string (NOT JSON-encoded)."
        ),
        input_schema={"type": "object", "additionalProperties": False, "properties": {}},
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["archived_nonce"],
            "properties": {
                "archived_nonce": {"type": "string", "description": "Exact plain-text ARCHIVE_SOURCE_NONCE value."},
            },
        },
        preset="file_review",
    )

    record = run_task(
        root,
        task,
        {},
        transport=cfg.transport,
        model=cfg.model,
        effort=cfg.effort,
        cli_path=str(cfg.program),
        material_root=material_root,
        materials=("source.txt",),
        timeout=180,
    )
    evidence_recorder(f"r13_{cfg.transport}", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
    assert record["output"]["archived_nonce"].strip() == nonce

    ws_path = Path(record["attempt_workspaces"][0]["workspace_path"])
    attempt_id = record["attempt_id"]
    orig_scratch_bytes = (ws_path / "scratch" / "archive_note.txt").read_bytes()
    assert orig_scratch_bytes.decode("utf-8").strip() == nonce

    # Inspect files view before archiving
    files_view = inspect_test_run_record(record["record_path"], view="files")
    indexed_paths = {item["path"] for item in files_view["attempts"][0]["files"]}
    assert "scratch/archive_note.txt" in indexed_paths
    assert "materials/source.txt" in indexed_paths

    schema = "real_arch_" + uuid.uuid4().hex[:16]
    with psycopg.connect(isolated_pg_url) as conn:
        for stmt in run_archive_ddl(schema):
            conn.execute(stmt)
        conn.commit()

    try:
        store = PostgresTestRunArchiveStore.from_dsn(isolated_pg_url, schema=schema)
        receipt_path = tmp_path / "archive_receipt.json"
        receipt = save_test_run_archive(root, record["record_path"], receipt_out=receipt_path, store=store)
        assert receipt["archive_status"] == "verified", receipt
        assert receipt["scene_complete"] is True, receipt
        assert receipt["attempt_ids"] == [attempt_id]

        # Read back and extract through a brand-new connection factory
        fresh_store = PostgresTestRunArchiveStore.from_dsn(isolated_pg_url, schema=schema)
        receipt_path.unlink()
        catalog = fresh_store.list_archives(task_id=task.task_id, status="completed", latest_per_run=True)
        evidence_recorder("r13_catalog", catalog)
        assert len(catalog["archives"]) == 1
        indexed = catalog["archives"][0]
        archive_id = indexed["archive_id"]
        assert indexed["run_id"] == record["run_id"] and indexed["task_version"] == task.version
        assert indexed["request_id"] == record["request_id"]
        assert indexed["input_tokens"] == record["usage"]["input_tokens"]
        restore_dir = tmp_path / "restored"
        restored = read_test_run_archive(root, archive_id=archive_id, view="output", extract_to=restore_dir, store=fresh_store)
        assert restored["verified"] is True
        assert restored["record_inspection"]["output"] == record["output"]
        assert (restore_dir / "attempts" / attempt_id / "scratch" / "archive_note.txt").read_bytes() == orig_scratch_bytes
        assert (restore_dir / "attempts" / attempt_id / "materials" / "source.txt").read_bytes() == source_bytes

        # Dry-run cleanup query must not delete anything
        query_res = cleanup_test_run_archive(root, archive_id=archive_id, query=True, store=fresh_store)
        assert query_res["archive_verified"] is True
        assert query_res["complete"] is True
        assert query_res["attempts"][0]["outcome"] == "cleanable"
        assert ws_path.is_dir()

        # Real cleanup deletes ONLY the Attempt workspace, preserving record_path, material_root, and restore_dir
        cleanup_res = cleanup_test_run_archive(root, archive_id=archive_id, query=False, store=fresh_store)
        assert cleanup_res["archive_verified"] is True
        assert cleanup_res["complete"] is True
        assert cleanup_res["attempts"][0]["outcome"] == "deleted"
        assert not ws_path.exists(), f"attempt workspace was not removed: {ws_path}"
        assert Path(record["record_path"]).is_file()
        assert (material_root / "source.txt").read_bytes() == source_bytes

        # Archive remains readable after local Attempt folder cleanup
        post_cleanup = read_test_run_archive(root, archive_id=archive_id, view="log", store=fresh_store)
        assert post_cleanup["verified"] is True
        assert post_cleanup["record_inspection"]["execution_log"]["attempts"]
    finally:
        with psycopg.connect(isolated_pg_url) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            conn.commit()


@pytest.mark.real_full
def test_r14a_frozen_dev24_local_definition_runs_real_cli(
    tmp_path: Path,
    any_primary_provider: RealProviderConfig,
    evidence_recorder,
) -> None:
    """R-14a: Load frozen dev24 local workflow definition and execute it on a real native CLI."""
    cfg = any_primary_provider
    root = tmp_path / "host"
    target = root / ".runtime" / "workflow" / "single_module" / "v1.json"
    target.parent.mkdir(parents=True)
    shutil.copyfile(_DEV24_FIXTURE, target)

    task = load_task(root, "single_module", "v1")
    assert task.task_id == "single_module"
    assert task.preset == "structured_output"

    nonce = fresh_nonce("dev24_local")
    record = run_task(
        root,
        task,
        {"value": nonce},
        transport=cfg.transport,
        model=cfg.model,
        effort=cfg.effort,
        cli_path=str(cfg.program),
        timeout=120,
    )
    evidence_recorder(f"r14a_{cfg.transport}", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
    assert isinstance(record["output"].get("value"), str) and record["output"]["value"].strip()


@pytest.mark.real_full
def test_r14b_frozen_dev24_postgres_definition_runs_real_cli(
    tmp_path: Path,
    any_primary_provider: RealProviderConfig,
    isolated_pg_url: str,
    evidence_recorder,
) -> None:
    """R-14b: Load frozen dev24 workflow from 5 legacy PostgreSQL tables (REPEATABLE READ) and run on a real CLI."""
    psycopg = _require_psycopg()
    cfg = any_primary_provider
    root = tmp_path / "host"
    doc = json.loads(_DEV24_FIXTURE.read_text(encoding="utf-8"))

    families = {
        "modules": "runtime_module_release",
        "workflows": "workflow_release",
        "schema_assets": "schema_asset_release",
        "prompt_bundles": "prompt_bundle_release",
        "execution_profiles": "execution_profile_release",
    }
    schema = "real_dev24_" + uuid.uuid4().hex[:16]
    with psycopg.connect(isolated_pg_url) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        for family, table in families.items():
            conn.execute(f"CREATE TABLE {schema}.{table} (payload JSONB NOT NULL)")
            for row in doc["bundle"][family]:
                conn.execute(f"INSERT INTO {schema}.{table} VALUES (%s::jsonb)", (json.dumps(row),))
        conn.commit()

    try:
        task = load_postgres_task(
            root,
            {
                "workflow_release_ref": doc["release_ref"],
                "workflow_release_sha256": doc["release_sha256"],
            },
            database_url_env="AGENT_RUNTIME_TEST_DATABASE_URL",
            schema=schema,
        )
        assert task.task_id == "single_module"

        nonce = fresh_nonce("dev24_pg")
        record = run_task(
            root,
            task,
            {"value": nonce},
            transport=cfg.transport,
            model=cfg.model,
            effort=cfg.effort,
            cli_path=str(cfg.program),
            timeout=120,
        )
        evidence_recorder(f"r14b_{cfg.transport}", record)
        assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
        assert isinstance(record["output"].get("value"), str) and record["output"]["value"].strip()
    finally:
        with psycopg.connect(isolated_pg_url) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            conn.commit()
