"""Native project output captured through the installed CLI, then verified in real PG."""
import json
import os
from pathlib import Path
import subprocess
import uuid

import pytest

from agent_runtime import PostgresTestRunArchiveStore, cleanup_test_run_archive, read_test_run_archive, run_archive_ddl, save_test_run_archive
from helpers import assert_completed_record, fresh_nonce
from test_real_setup_and_wheel import built_wheel, installed_setup


@pytest.mark.real_full
def test_r19_installed_project_deliverable_survives_archive_cleanup(tmp_path, installed_setup, any_primary_provider, isolated_pg_url, evidence_recorder):
    import psycopg
    cfg = any_primary_provider
    root, project = tmp_path / "host", tmp_path / "项目 (native)"
    root.mkdir(); project.mkdir()
    nonce = fresh_nonce("delivery")
    input_path = tmp_path / "input.json"
    input_path.write_text(json.dumps({"nonce": nonce}), encoding="utf-8")
    definition = tmp_path / "task.json"
    definition.write_text(json.dumps({"task_id": "real_delivery", "version": "v1", "preset": "code_change",
        "prompt": "Write the exact plain-text input.nonce to out/report.txt inside working_directory, using UTF-8 without BOM. Return that exact plain-text nonce as nonce in structured output.",
        "input_schema": {"type": "object", "properties": {"nonce": {"type": "string"}}, "required": ["nonce"], "additionalProperties": False},
        "output_schema": {"type": "object", "properties": {"nonce": {"type": "string"}}, "required": ["nonce"], "additionalProperties": False}}), encoding="utf-8")
    # Register using the installed package in its own interpreter; no repository import.
    scripts = installed_setup.parent
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    code = "import json,sys;from pathlib import Path;from agent_runtime import TaskDefinition,register_task;register_task(Path(sys.argv[1]),TaskDefinition.from_dict(json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))))"
    registered = subprocess.run([str(python), "-I", "-c", code, str(root), str(definition)],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=30)
    assert registered.returncode == 0, registered.stderr
    executable = scripts / ("agent-runtime-test-run.exe" if os.name == "nt" else "agent-runtime-test-run")
    result = subprocess.run([str(executable), "--root", str(root), "--task", "real_delivery", "--input", str(input_path),
        "--transport", cfg.transport, "--model", cfg.model, "--effort", cfg.effort, "--cli-path", str(cfg.program),
        "--project-directory", str(project), "--native-project", "--deliverable", "out/report.txt",
        "--context-tag", "project=delivery_fixture", "--context-tag", "business_schema=fixture_only", "--progress"],
        cwd=tmp_path, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=240)
    evidence_recorder("r19_console", {"stdout": result.stdout, "stderr": result.stderr})
    assert result.returncode == 0, (result.stdout, result.stderr)
    record = json.loads(result.stdout)
    evidence_recorder("r19_run", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
    assert record["output"] == {"nonce": nonce}
    assert record["context_refs"] == {"project": "delivery_fixture", "business_schema": "fixture_only"}
    assert Path(record["execution_host"]["python_executable"]).resolve() == python.resolve()
    row = record["deliverables"][0]
    assert row["status"] == "captured"
    attempt = Path(record["attempt_workspaces"][0]["workspace_path"])
    original = (project / "out/report.txt").read_bytes()
    assert original.decode().strip() == nonce and (attempt / row["snapshot_path"]).read_bytes() == original
    # A later project edit must not change this run's snapshot.
    (project / "out/report.txt").write_bytes(b"subsequent project edit")
    schema = "real_delivery_" + uuid.uuid4().hex[:16]
    with psycopg.connect(isolated_pg_url) as connection:
        for sql in run_archive_ddl(schema):
            connection.execute(sql)
    try:
        store = PostgresTestRunArchiveStore.from_dsn(isolated_pg_url, schema=schema)
        receipt_path = tmp_path / "receipt.json"
        receipt = save_test_run_archive(root, record["record_path"], receipt_out=receipt_path, store=store)
        assert receipt["archive_status"] == "verified" and receipt["scene_complete"]
        receipt_path.unlink()
        identifier = store.list_archives(run_id=record["run_id"], latest_per_run=True)["archives"][0]["archive_id"]
        assert cleanup_test_run_archive(root, archive_id=identifier, store=store)["complete"]
        restored = read_test_run_archive(root, archive_id=identifier, extract_to=tmp_path / "restored", store=store)
        evidence_recorder("r19_restored", restored)
        assert restored["record_inspection"]["context_refs"] == record["context_refs"]
        assert restored["record_inspection"]["execution_host"] == record["execution_host"]
        assert (tmp_path / "restored/attempts" / record["attempt_id"] / row["snapshot_path"]).read_bytes() == original
        assert (project / "out/report.txt").read_bytes() == b"subsequent project edit"
    finally:
        with psycopg.connect(isolated_pg_url) as connection:
            connection.execute(f"DROP SCHEMA {schema} CASCADE")
