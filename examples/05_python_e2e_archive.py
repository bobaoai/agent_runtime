"""Python API end-to-end sample (real native CLI + optional isolated PostgreSQL archive).

Usage:
    # Offline validation of all example definitions/schemas (zero model calls):
    python examples/05_python_e2e_archive.py --validate-only

    # Real native CLI run (deliverable capture + local list + tools trace):
    python examples/05_python_e2e_archive.py --transport claude_cli --model claude-sonnet-5-5 --effort low

    # Real native CLI + isolated PostgreSQL archive/list/restore/cleanup-query:
    python examples/05_python_e2e_archive.py --transport claude_cli --model claude-sonnet-5-5 --effort low `
        --pg-dsn postgresql://postgres@127.0.0.1:54329/postgres
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import uuid

from agent_runtime import (
    PostgresTestRunArchiveStore,
    TaskDefinition,
    cleanup_test_run_archive,
    extract_tool_trace,
    inspect_test_run_record,
    list_local_runs,
    list_test_run_archives,
    read_test_run_archive,
    register_task,
    run_archive_ddl,
    run_task,
    save_test_run_archive,
    task_from_source,
)
from agent_runtime.deliverables import normalize_context, normalize_deliverables


def validate_examples_offline() -> None:
    """Validate all JSON task definitions, module sources, deliverables, and context rules without calling a model."""
    examples_dir = Path(__file__).resolve().parent
    for rel in ("01_structured_output/task.json", "03_code_change_deliverables/task.json", "04_mcp_native_project/task.json"):
        doc = json.loads((examples_dir / rel).read_text(encoding="utf-8"))
        task = TaskDefinition.from_dict(doc)
        print(f"OK task JSON: {rel} -> {task.task_id}@{task.version} ({task.preset}, sha256={task.sha256[:12]})")

    mod_task = task_from_source(examples_dir / "02_file_review/module", version="v1", preset="file_review")
    print(f"OK module source: 02_file_review/module -> {mod_task.task_id}@{mod_task.version} ({mod_task.preset})")

    for rel in ("01_structured_output/input.json", "02_file_review/input.json",
                "03_code_change_deliverables/input.json", "04_mcp_native_project/input.json",
                "04_mcp_native_project/mcp_config.example.json"):
        json.loads((examples_dir / rel).read_text(encoding="utf-8"))
        print(f"OK JSON file: {rel}")

    assert normalize_deliverables(("out/change_summary.md", "calc.py")) == ("out/change_summary.md", "calc.py")
    assert normalize_context({"project": "demo_calc", "ticket": "DEMO-03"}) == {"project": "demo_calc", "ticket": "DEMO-03"}
    print("Offline example validation passed.")


def run_e2e(args: argparse.Namespace) -> int:
    work_dir = Path(args.work_dir).resolve() if args.work_dir else Path(tempfile.mkdtemp(prefix="agent_runtime_ex05_"))
    root = work_dir / "host"
    project = work_dir / "project"
    root.mkdir(parents=True, exist_ok=True)
    project.mkdir(parents=True, exist_ok=True)

    nonce = "ex05_" + uuid.uuid4().hex[:10]
    task = TaskDefinition(
        task_id="example_python_e2e",
        version="v1",
        preset="code_change",
        prompt=(
            "Write the exact plain-text input.nonce to `out/report.txt` inside working_directory "
            "(UTF-8 without BOM), then return that exact plain-text nonce in the `nonce` output field."
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["nonce"],
            "properties": {"nonce": {"type": "string"}},
        },
        output_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["nonce"],
            "properties": {"nonce": {"type": "string", "description": "Exact plain-text nonce string."}},
        },
    )

    registration = register_task(root, task)
    print(f"[1] Registered {task.task_id}@{task.version} sha256={registration['selection']['definition_sha256'][:12]}")

    def on_progress(snapshot) -> None:
        if snapshot.update_trigger in {"process_started", "process_finished"}:
            print(
                f"    [progress] pid={snapshot.process_id} elapsed={snapshot.elapsed_seconds:.1f}s "
                f"stdout={snapshot.stdout_byte_count}B running={snapshot.process_running}",
                file=sys.stderr,
                flush=True,
            )

    record = run_task(
        root,
        task,
        {"nonce": nonce},
        transport=args.transport,
        model=args.model,
        effort=args.effort,
        cli_path=args.cli_path,
        project_directory=project,
        deliverables=("out/report.txt",),
        context_refs={"example": "05_python_e2e_archive", "env": "local"},
        request_id="req_" + nonce,
        progress_observer=on_progress,
        timeout=180,
    )
    print(f"[2] Run finished: run_id={record['run_id']} status={record['status']} output={record['output']}")
    if record["status"] != "completed":
        print(f"    failure_detail={record['failure_detail']}", file=sys.stderr)
        return 130 if record["status"] == "cancelled" else 1
    captures = record.get("deliverables") or []
    if len(captures) != 1 or captures[0]["status"] != "captured":
        print(f"    deliverable capture incomplete: {captures}", file=sys.stderr)
        return 130 if any(row["status"] == "cancelled" for row in captures) else 1
    expected = nonce.encode("utf-8")
    snapshot = Path(record["attempt_workspaces"][0]["workspace_path"]) / captures[0]["snapshot_path"]
    if (record["output"] != {"nonce": nonce} or (project / "out/report.txt").read_bytes() != expected
            or snapshot.read_bytes() != expected):
        print("    output, project file and captured snapshot must match the exact nonce bytes", file=sys.stderr)
        return 1

    local_list = list_local_runs(root, task_id=task.task_id, limit=5)
    trace = extract_tool_trace(record)
    inspected = inspect_test_run_record(record["record_path"], view="summary")
    print(
        f"[3] Local inspection: listed={len(local_list['runs'])} live_state={local_list['runs'][0]['live_state']} "
        f"tool_calls={trace['summary']['total_calls']} warnings={trace['parse_warnings']} "
        f"deliverables={[(d['declared_path'], d['status']) for d in inspected['deliverables']]}"
    )

    if not args.pg_dsn:
        print(f"[4] Skipped PostgreSQL archive (pass --pg-dsn to an isolated test DB to exercise PG archive). WorkDir={work_dir}")
        return 0

    import psycopg

    schema = "example_arch_" + uuid.uuid4().hex[:12]
    with psycopg.connect(args.pg_dsn) as conn:
        for statement in run_archive_ddl(schema):
            conn.execute(statement)
        conn.commit()
    archive_demo_complete = False
    try:
        store = PostgresTestRunArchiveStore.from_dsn(args.pg_dsn, schema=schema)
        receipt_path = work_dir / "archive_receipt.json"
        receipt = save_test_run_archive(root, record["record_path"], receipt_out=receipt_path, store=store)
        print(f"[4] Archived to PG schema={schema}: archive_id={receipt['archive_id']} status={receipt['archive_status']}")
        if receipt["archive_status"] != "verified":
            print(f"    archive verification failed; keep receipt {receipt_path} for storage-only recovery", file=sys.stderr)
            return 1

        # Simulate editing project file & losing local receipt, then recover purely by archive_id
        (project / "out/report.txt").write_text("subsequent project edit", encoding="utf-8")
        receipt_path.unlink()

        catalog = list_test_run_archives(root, store=store, run_id=record["run_id"], latest_per_run=True)
        archive_id = catalog["archives"][0]["archive_id"]
        restore_dir = work_dir / "restored"
        restored = read_test_run_archive(root, archive_id=archive_id, view="tools", extract_to=restore_dir, store=store)
        query_cleanup = cleanup_test_run_archive(root, archive_id=archive_id, query=True, store=store)
        restored_bytes = (restore_dir / "attempts" / record["attempt_id"] / "deliverables/out/report.txt").read_bytes()
        if not restored["verified"] or restored_bytes != expected or not query_cleanup["complete"]:
            print("    archive restoration or cleanup query did not pass", file=sys.stderr)
            return 1
        archive_demo_complete = True
        print(
            f"[5] Recovered by archive_id={archive_id}: restored_nonce={nonce!r} "
            f"cleanup_query_complete={query_cleanup['complete']} WorkDir={work_dir}"
        )
    finally:
        if archive_demo_complete:
            with psycopg.connect(args.pg_dsn) as conn:
                conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
                conn.commit()
        else:
            print(f"    kept isolated schema={schema} and WorkDir={work_dir} for inspection", file=sys.stderr)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Agent Runtime v0.3 Python API end-to-end sample.")
    parser.add_argument("--validate-only", action="store_true", help="Validate all example files offline without calling a model.")
    parser.add_argument("--transport", choices=("claude_cli", "codex_cli"), default="claude_cli")
    parser.add_argument("--model", default="claude-sonnet-5-5")
    parser.add_argument("--effort", default="low")
    parser.add_argument("--cli-path")
    parser.add_argument("--work-dir")
    parser.add_argument("--pg-dsn", help="Optional isolated PostgreSQL test DSN (never point at production).")
    args = parser.parse_args()
    if args.validate_only:
        validate_examples_offline()
        return 0
    return run_e2e(args)


if __name__ == "__main__":
    raise SystemExit(main())
