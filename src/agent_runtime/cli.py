"""Small public command surfaces for registration, execution, inspection and setup."""
import argparse
import json
import os
from pathlib import Path
import sys

from . import __version__
from .definitions import (PRESETS, TaskDefinition, json_bytes, load_selection, load_task, ordinary_path,
                          read_json, register_task, _task_from_source, task_from_document, task_selection)
from .foundation.foundation_json_encoding import write_stdout_line
from .task_store import _store_name
from .call_inputs import CallValidationError, CALL_CHECK_SCHEMA, checked, check_result, select_cli_environment


def _new_output(path, document):
    if path is not None:
        with Path(path).open("xb") as stream:
            stream.write(json_bytes(document) + b"\n")


def _perform(operation):
    try:
        value = operation()
        status = 1 if value.get("status") == "failed" else 130 if value.get("status") == "cancelled" else 0
        if value.get("schema_version") == CALL_CHECK_SCHEMA:
            status = 0 if value.get("valid") is True and value.get("errors") == [] else 1
        if value.get("schema_version") == "runtime_run_record_v1":
            if any(row["status"] == "cancelled" for row in (value.get("deliverables") or [])):
                status = 130
            elif status != 130 and any(row["status"] != "captured" for row in (value.get("deliverables") or [])):
                status = 1
        write_stdout_line(json_bytes(value).decode())
        return status
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        from .archive import _safe_error
        text = json_bytes(_safe_error(exc)).decode() + "\n"
        buffer = getattr(sys.stderr, "buffer", None)
        if buffer is not None:
            buffer.write(text.encode("utf-8"))
        else:
            sys.stderr.write(text)
        return 1


def _parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--version-info", action="version", version="agent-runtime-core " + __version__)
    return parser


def _progress_printer():
    """Display bounded process facts on stderr; never echo provider text or arguments."""
    last_elapsed = -float("inf")

    def observe(snapshot):
        nonlocal last_elapsed
        if (snapshot.update_trigger not in {"process_started", "process_finished", "observation_stopped"}
                and snapshot.elapsed_seconds - last_elapsed < 1):
            return
        last_elapsed = snapshot.elapsed_seconds
        print(f"runtime pid={snapshot.process_id} elapsed={snapshot.elapsed_seconds:.1f}s "
              f"stdout={snapshot.stdout_byte_count}B stderr={snapshot.stderr_byte_count}B "
              f"state={'running' if snapshot.process_running else 'stopped'}", file=sys.stderr, flush=True)

    return observe


def _archive_after_run(args, record):
    """Compose existing storage operations; never change or re-execute the run."""
    from uuid import uuid4
    from .archive import save_test_run_archive, cleanup_test_run_archive, _safe_error
    from .setup import _shell_command
    receipt_path = (args.archive_receipt_out or Path(record["record_path"]).parent /
                    ("archive_receipt_" + uuid4().hex + ".json")).absolute()
    result = {"run": record, "archive": None, "cleanup": None, "receipt_path": None, "recovery": []}
    capture_cancelled = any(row["status"] == "cancelled" for row in (record.get("deliverables") or []))
    cancelled = record["status"] == "cancelled" or capture_cancelled
    root_args = ("--root", str(Path(args.root).resolve()))
    def save_recovery(when):
        new_receipt = receipt_path.with_name("archive_receipt_" + uuid4().hex + ".json")
        return {"when": when, "command": _shell_command("agent-runtime-archive", "save", *root_args,
            "--record", record["record_path"], "--receipt-out", str(new_receipt))}
    if cancelled:
        result.update(status="cancelled", archive={"archive_status": "not_run", "reason": "capture_cancelled" if capture_cancelled else "run_cancelled"})
        result["recovery"].append(save_recovery("only if you explicitly choose to archive the cancelled run"))
        return result
    try:
        result["archive"] = save_test_run_archive(args.root, record["record_path"], receipt_out=receipt_path)
    except (Exception, KeyboardInterrupt) as exc:
        cancelled |= isinstance(exc, KeyboardInterrupt)
        result["archive"] = {"archive_status": "unknown", "error": _safe_error(exc)}
        result["recovery"].append({"when": "locate any committed archive before saving again",
            "command": _shell_command("agent-runtime-archive", "list", *root_args, "--run-id", record["run_id"])})
        result["recovery"].append(save_recovery("only after confirming no archive committed and repairing storage"))
    try:
        result["receipt_path"] = str(receipt_path) if receipt_path.is_file() else None
    except OSError:
        pass
    receipt = result["archive"]
    if receipt["archive_status"] == "readback_failed":
        reference = ("--receipt", result["receipt_path"]) if result["receipt_path"] else ("--archive-id", receipt["archive_id"])
        result["recovery"].append({"when": "retry verification of this same archive",
            "command": _shell_command("agent-runtime-archive", "read", *root_args, *reference)})
    elif receipt["archive_status"] == "write_failed":
        result["recovery"].append({"when": "check whether the write committed despite the error",
            "command": _shell_command("agent-runtime-archive", "read", *root_args, "--archive-id", receipt["archive_id"])})
        result["recovery"].append(save_recovery("only if the archive is absent and storage is repaired"))
    if receipt["archive_status"] == "verified" and args.archive_cleanup:
        try:
            result["cleanup"] = cleanup_test_run_archive(args.root, receipt)
        except (Exception, KeyboardInterrupt) as exc:
            cancelled |= isinstance(exc, KeyboardInterrupt)
            result["cleanup"] = {"complete": False, "error": _safe_error(exc)}
        if not result["cleanup"]["complete"]:
            result["recovery"].append({"when": "inspect cleanup blockers without deleting anything",
                "command": _shell_command("agent-runtime-archive", "cleanup", *root_args, "--archive-id", receipt["archive_id"], "--query")})
    succeeded = record["status"] == "completed" and receipt["archive_status"] == "verified"
    succeeded &= all(row["status"] == "captured" for row in (record.get("deliverables") or []))
    succeeded &= not args.archive_cleanup or bool(result["cleanup"] and result["cleanup"]["complete"])
    result["status"] = "cancelled" if cancelled else "completed" if succeeded else "failed"
    return result


def registry_main(argv=None):
    """CLI entry point for ``agent-runtime-registry`` (register/load/select versioned tasks)."""
    parser = _parser("Register and read versioned tasks. Definitions never select a model.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("register-module", "register-reviewer"):
        command = commands.add_parser(name)
        command.add_argument("--root", required=True, type=Path)
        command.add_argument("--source", type=Path)
        command.add_argument("--source-root", type=Path)
        command.add_argument("--skill-id")
        command.add_argument("--module-id")
        command.add_argument("--workflow-id")
        command.add_argument("--version", required=True)
        command.add_argument("--preset", choices=PRESETS)
        command.add_argument("--mcp-connection", action="append")
        command.add_argument("--max-attempts", type=int, default=1)
        command.add_argument("--selection-out", type=Path)
        command.add_argument("--store", type=_store_name, help="Named PostgreSQL release_stores binding; default is local registration.")
    register = commands.add_parser("register")
    register.add_argument("--root", required=True, type=Path)
    register.add_argument("--bundle", required=True, type=Path)
    register.add_argument("--selection-out", type=Path)
    register.add_argument("--store", type=_store_name)
    for name in ("load", "select"):
        command = commands.add_parser(name)
        command.add_argument("--root", required=True, type=Path)
        command.add_argument("--selection", type=Path)
        command.add_argument("--workflow")
        command.add_argument("--id")
        command.add_argument("--kind", choices=("module", "workflow", "task"), default="task")
        command.add_argument("--raw", action="store_true", help="read stored definition data, including retired Workflow shapes")
        command.add_argument("--version")
        command.add_argument("--selection-out", type=Path)
        command.add_argument("--store", type=_store_name)
    args = parser.parse_args(argv)
    if args.store is not None and (getattr(args, "selection", None) or getattr(args, "raw", False) or getattr(args, "kind", "task") != "task"):
        parser.error("--store uses a v0.3 task id/version; it cannot accompany --selection, --raw or legacy --kind")

    def save(task):
        if args.store is None:
            return register_task(args.root, task)
        from .task_store import open_task_store, postgres_task_selection
        open_task_store(args.root, args.store).register(task)
        return {"task": task.as_dict(), "selection": postgres_task_selection(args.store, task)}

    def operation():
        if args.command.startswith("register-"):
            if args.max_attempts != 1:
                raise ValueError("automatic retries were retired; use an explicit new invocation after inspecting a failure")
            source = args.source
            if source is None:
                if not args.skill_id or not args.module_id:
                    raise ValueError("provide --source or --skill-id and --module-id")
                source = (args.source_root or args.root) / ".claude/skills" / args.skill_id / "runtime_modules" / args.module_id
            task = _task_from_source(source, version=args.version, preset=args.preset,
                                    task_id=args.workflow_id, mcp_connections=args.mcp_connection,
                                    default_preset="file_review" if args.command == "register-reviewer" else "structured_output")
            result = save(task)
        elif args.command == "register":
            document = read_json(ordinary_path(args.bundle))
            if "modules" in document:
                family, kind = ("workflows", "workflow") if len(document.get("workflows", [])) == 1 else ("modules", "module")
                if len(document.get(family, [])) != 1:
                    raise ValueError("bundle import requires one task target")
                target = document[family][0]
                document = {"schema_version": "local_runtime_registration_v1", "bundle": document, "kind": kind,
                    "subject_id": target[kind + "_id"], "version": target[kind + "_version"],
                    "release_ref": target["release_ref"], "release_sha256": target["release_sha256"]}
            if document.get("schema_version") == "local_runtime_registration_v1":
                from .legacy import read_legacy_task
                task = read_legacy_task(document)
            else:
                task = task_from_document(document)
            result = save(task)
        else:
            if args.raw:
                if args.selection:
                    raise ValueError("--raw uses --id/--workflow and optional --kind/--version")
                from .definitions import load_raw_definition
                return {"raw_definition": load_raw_definition(args.root, args.workflow or args.id, args.version, kind=args.kind)}
            if args.store is not None:
                from .task_store import open_task_store, postgres_task_selection
                task = open_task_store(args.root, args.store).load(args.workflow or args.id, args.version)
                selection = postgres_task_selection(args.store, task)
            elif args.selection:
                selection = read_json(args.selection)
                task = load_selection(args.root, selection)
            else:
                task = load_task(args.root, args.workflow or args.id, args.version)
                selection = task_selection(args.root, task)
            result = {"task": task.as_dict(), "selection": selection}
        _new_output(args.selection_out, result["selection"])
        return result
    return _perform(operation)


def run_main(argv=None):
    """CLI entry point for ``agent-runtime-test-run`` (execute one task, optional deliverables & archive)."""
    parser = _parser("Run one registered task through Claude, Codex or Antigravity; save a local record.")
    parser.add_argument("--root", type=Path, required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--workflow", "--task", dest="task_id")
    target.add_argument("--selection", type=Path)
    target.add_argument("--workflow-ref")
    parser.add_argument("--workflow-sha256")
    parser.add_argument("--release-database-url-env")
    parser.add_argument("--release-schema")
    parser.add_argument("--definition-store", type=_store_name, help="Load --task from this named PostgreSQL release_stores binding.")
    parser.add_argument("--version")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--transport", choices=("claude_cli", "codex_cli", "antigravity_cli"))
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("--run-timeout-seconds", type=int)
    parser.add_argument("--cli-path", "--cli", dest="cli_path")
    parser.add_argument("--project-directory", type=Path)
    parser.add_argument("--native-project", action="store_true")
    parser.add_argument("--codex-execution-mode", choices=("configured", "host"),
                        help="host is the default for every preset; configured explicitly opts into Codex sandbox permissions")
    parser.add_argument("--material-root", type=Path)
    parser.add_argument("--material", action="append", default=[])
    parser.add_argument("--all-materials", action="store_true")
    parser.add_argument("--read-only-dependency", action="append", default=[])
    parser.add_argument("--command-permit", action="append", default=[],
                        help="repeatable native command rule: Claude 'python *'; Antigravity 'regex:^...$' "
                             "(escape regex metacharacters, not a shell glob); unsupported by Codex")
    parser.add_argument("--request-id")
    parser.add_argument("--agent-env", action="append", default=[], metavar="NAME", help="Explicit business environment name; value comes from this process environment (repeatable).")
    parser.add_argument("--check", action="store_true", help="Validate this invocation without Provider calls or Runtime writes; caller-owned login checks remain required.")
    parser.add_argument("--record-out", type=Path)
    parser.add_argument("--progress", action="store_true",
                        help="show PID, elapsed time and output byte counts on stderr; stdout remains result JSON")
    parser.add_argument("--archive", action="store_true", help="After execution, explicitly save and verify its archive; return separate run/archive outcomes.")
    parser.add_argument("--archive-receipt-out", type=Path, help="New receipt path; default is a new file beside the local run record.")
    parser.add_argument("--archive-cleanup", action="store_true", help="With --archive, clean only owned Attempts after verified readback.")
    parser.add_argument("--deliverable", action="append", default=[], metavar="RELPATH", help="Copy this declared project file after confirmed stop (repeatable).")
    parser.add_argument("--context-tag", action="append", default=[], metavar="KEY=VALUE", help="Caller-declared nonsecret context; values are stored verbatim as strings.")
    parser.add_argument("--max-deliverable-bytes", type=int)
    parser.add_argument("--max-deliverable-total-bytes", type=int)
    args = parser.parse_args(argv)
    if args.definition_store is not None and not args.task_id:
        parser.error("--definition-store requires --task; selections already carry their store")
    if args.version is not None and not args.task_id:
        parser.error("--version requires --task; selections and references already identify their definition")
    if not args.workflow_ref and any(value is not None for value in (args.workflow_sha256, args.release_database_url_env, args.release_schema)):
        parser.error("release-reference options require --workflow-ref")
    if args.material and args.all_materials:
        parser.error("--material and --all-materials are mutually exclusive")
    if (args.material or args.all_materials) and args.material_root is None:
        parser.error("material selection requires --material-root")
    context = {}
    for item in args.context_tag:
        key, separator, value = item.partition("=")
        if not separator or not key or key in context:
            parser.error("--context-tag requires unique KEY=VALUE entries")
        context[key] = value
    if not args.deliverable and (args.max_deliverable_bytes is not None or args.max_deliverable_total_bytes is not None):
        parser.error("deliverable byte limits require --deliverable")
    if args.deliverable and args.project_directory is None:
        parser.error("--deliverable requires --project-directory")
    if any(value is not None and value < 1 for value in (args.max_deliverable_bytes, args.max_deliverable_total_bytes)):
        parser.error("deliverable byte limits must be positive")
    if not args.archive and (args.archive_receipt_out is not None or args.archive_cleanup):
        parser.error("--archive-receipt-out and --archive-cleanup require --archive")
    if args.archive_receipt_out and (os.path.lexists(args.archive_receipt_out) or not args.archive_receipt_out.parent.is_dir()):
        parser.error("--archive-receipt-out must be a new file in an existing directory")
    if args.archive_receipt_out and args.record_out and args.archive_receipt_out.resolve() == args.record_out.resolve():
        parser.error("record output and archive receipt must be different files")

    def inputs():
        from .foundation.foundation_environment_setup import load_runtime_config
        config = checked("/config", "invalid_value", lambda: load_runtime_config(args.root), message="Invalid Runtime configuration")
        reserved = [entry["database_url_env"] for entry in config["release_stores"].values()]
        if args.release_database_url_env is not None:
            reserved.append(args.release_database_url_env)
        agent_environment = select_cli_environment(args.agent_env, extra_reserved=reserved)
        if args.archive and config["run_archive"] is None:
            raise CallValidationError("/archive", "missing_resource", "--archive requires a run_archive binding in root/.runtime/config.json before execution")
        if args.record_out:
            if os.path.lexists(args.record_out):
                raise CallValidationError("/record_out", "invalid_value", "record output already exists")
            if not args.record_out.parent.is_dir():
                raise CallValidationError("/record_out", "missing_resource", "record output parent directory does not exist")
        if args.workflow_ref:
            from .legacy import load_postgres_task
            task = checked("/workflow_ref", "invalid_selection", lambda: load_postgres_task(args.root,
                {"workflow_release_ref": args.workflow_ref, "workflow_release_sha256": args.workflow_sha256},
                database_url_env=args.release_database_url_env, schema=args.release_schema))
        elif args.definition_store is not None:
            from .task_store import open_task_store
            task = checked("/definition_store", "invalid_selection", lambda: open_task_store(args.root, args.definition_store).load(args.task_id, args.version))
        else:
            task = checked("/selection" if args.selection else "/task", "invalid_selection",
                lambda: load_selection(args.root, args.selection) if args.selection else load_task(args.root, args.task_id, args.version))
        payload = checked("/input", "invalid_value", lambda: read_json(args.input), message="Cannot read input JSON")
        options = dict(transport=args.transport, model=args.model, effort=args.effort,
            timeout=args.run_timeout_seconds, cli_path=args.cli_path, project_directory=args.project_directory,
            native_project=args.native_project, codex_execution_mode=args.codex_execution_mode,
            material_root=args.material_root, materials=None if args.all_materials else args.material,
            read_only_dependencies=args.read_only_dependency, command_permits=args.command_permit, request_id=args.request_id,
            deliverables=args.deliverable, context_refs=context, agent_environment=agent_environment,
            **{name: value for name, value in (("max_deliverable_bytes", args.max_deliverable_bytes),
                ("max_deliverable_total_bytes", args.max_deliverable_total_bytes)) if value is not None})
        return task, payload, options

    def operation():
        from .runtime import run_task
        from .call_inputs import check_task
        try:
            task, payload, options = inputs()
        except CallValidationError as exc:
            if args.check:
                return check_result(exc)
            raise
        if args.check:
            return check_task(args.root, task, payload, **options)
        result = run_task(args.root, task, payload, **options, progress_observer=_progress_printer() if args.progress else None)
        _new_output(args.record_out, result)
        return _archive_after_run(args, result) if args.archive else result
    return _perform(operation)


def inspect_main(argv=None):
    """CLI entry point for ``agent-runtime-inspect`` (list local runs or inspect one saved record)."""
    parser = _parser("Read saved Runtime records without running a task.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--test-run-record", "--record", type=Path, dest="record")
    target.add_argument("--list", action="store_true", dest="list_runs")
    target.add_argument("--providers", action="store_true", help="Show Runtime-supported presets, command rule syntax and sandbox defaults.")
    target.add_argument("--discard-local", action="store_true", help="Preview expiry-based discard of owned Attempt files, without archive verification.")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--task")
    parser.add_argument("--status", choices=("running", "completed", "failed", "cancelled"))
    parser.add_argument("--transport", choices=("claude_cli", "codex_cli", "antigravity_cli"))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--view", choices=("summary", "output", "log", "files", "tools", "launch"))
    parser.add_argument("--retention-seconds", type=int)
    parser.add_argument("--apply", action="store_true", help="Execute --discard-local; otherwise it only previews.")
    parser.add_argument("--hold", action="store_true", help="Retain local Attempts still needed by another owner.")
    args = parser.parse_args(argv)
    from .run_records import inspect_test_run_record, list_local_runs, discard_local_attempts
    if args.providers:
        if any(value is not None for value in (args.root, args.task, args.status, args.transport, args.limit, args.view, args.retention_seconds)) or args.apply or args.hold:
            parser.error("--providers does not accept record or retention options")
        from .providers import provider_capabilities
        return _perform(lambda: {"providers": provider_capabilities()})
    if args.discard_local:
        if args.root is None or args.retention_seconds is None or args.retention_seconds < 1:
            parser.error("--discard-local requires --root and positive --retention-seconds")
        if any(value is not None for value in (args.view, args.status, args.transport, args.limit)):
            parser.error("--discard-local accepts --task, not list/view filters")
        return _perform(lambda: discard_local_attempts(args.root, retention_seconds=args.retention_seconds,
            query=not args.apply, retention_hold=args.hold, task_id=args.task))
    if args.retention_seconds is not None or args.apply or args.hold:
        parser.error("retention, --apply and --hold require --discard-local")
    if args.list_runs:
        if args.root is None or args.view is not None or (args.limit is not None and args.limit < 1):
            parser.error("--list requires --root, a positive --limit, and no --view")
        return _perform(lambda: list_local_runs(args.root, task_id=args.task, status=args.status,
                                                transport=args.transport, limit=args.limit or 50))
    if any(value is not None for value in (args.root, args.task, args.status, args.transport, args.limit)):
        parser.error("--root and list filters require --list")
    return _perform(lambda: inspect_test_run_record(args.record, view=args.view or "summary"))
