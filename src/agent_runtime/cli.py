"""Small public command surfaces for registration, execution, inspection and setup."""
import argparse
import json
import os
from pathlib import Path
import sys

from . import __version__
from .definitions import (PRESETS, TaskDefinition, json_bytes, load_selection, load_task, ordinary_path,
                          read_json, register_task, task_from_source, task_selection)
from .foundation.foundation_json_encoding import write_stdout_line


def _new_output(path, document):
    if path is not None:
        with Path(path).open("xb") as stream:
            stream.write(json_bytes(document) + b"\n")


def _perform(operation):
    try:
        value = operation()
        write_stdout_line(json_bytes(value).decode())
        return 1 if value.get("status") == "failed" else 130 if value.get("status") == "cancelled" else 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        text = json_bytes({"error_type": type(exc).__name__, "detail": str(exc)}).decode() + "\n"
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


def registry_main(argv=None):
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
        command.add_argument("--preset", choices=PRESETS, default="file_review" if name == "register-reviewer" else "structured_output")
        command.add_argument("--mcp-connection", action="append", default=[])
        command.add_argument("--max-attempts", type=int, default=1)
        command.add_argument("--selection-out", type=Path)
    register = commands.add_parser("register")
    register.add_argument("--root", required=True, type=Path)
    register.add_argument("--bundle", required=True, type=Path)
    register.add_argument("--selection-out", type=Path)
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
    args = parser.parse_args(argv)

    def operation():
        if args.command.startswith("register-"):
            if args.max_attempts != 1:
                raise ValueError("automatic retries were retired; use an explicit new invocation after inspecting a failure")
            source = args.source
            if source is None:
                if not args.skill_id or not args.module_id:
                    raise ValueError("provide --source or --skill-id and --module-id")
                source = (args.source_root or args.root) / ".claude/skills" / args.skill_id / "runtime_modules" / args.module_id
            task = task_from_source(source, version=args.version, preset=args.preset,
                                    task_id=args.workflow_id, mcp_connections=args.mcp_connection)
            result = register_task(args.root, task)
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
                task = TaskDefinition.from_dict(document.get("definition", document))
            result = register_task(args.root, task)
        else:
            if args.raw:
                if args.selection:
                    raise ValueError("--raw uses --id/--workflow and optional --kind/--version")
                from .definitions import load_raw_definition
                return {"raw_definition": load_raw_definition(args.root, args.workflow or args.id, args.version, kind=args.kind)}
            task = load_selection(args.root, args.selection) if args.selection else load_task(args.root, args.workflow or args.id, args.version)
            result = {"task": task.as_dict(), "selection": task_selection(args.root, task)}
        _new_output(args.selection_out, result["selection"])
        return result
    return _perform(operation)


def run_main(argv=None):
    parser = _parser("Run one registered task through Claude, Codex or Antigravity; save a local record.")
    parser.add_argument("--root", type=Path, required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--workflow", "--task", dest="task_id")
    target.add_argument("--selection", type=Path)
    target.add_argument("--workflow-ref")
    parser.add_argument("--workflow-sha256")
    parser.add_argument("--release-database-url-env")
    parser.add_argument("--release-schema")
    parser.add_argument("--version")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--transport", choices=("claude_cli", "codex_cli", "antigravity_cli"))
    parser.add_argument("--model")
    parser.add_argument("--effort")
    parser.add_argument("--run-timeout-seconds", type=int)
    parser.add_argument("--cli-path", "--cli", dest="cli_path")
    parser.add_argument("--project-directory", type=Path)
    parser.add_argument("--native-project", action="store_true")
    parser.add_argument("--codex-execution-mode", choices=("configured", "host"), default="host",
                        help="host is the default for every preset; configured explicitly opts into Codex sandbox permissions")
    parser.add_argument("--material-root", type=Path)
    parser.add_argument("--material", action="append", default=[])
    parser.add_argument("--all-materials", action="store_true")
    parser.add_argument("--read-only-dependency", action="append", default=[])
    parser.add_argument("--command-permit", action="append", default=[],
                        help="repeatable native command rule: Claude 'python *'; Antigravity 'regex:^...$' "
                             "(escape regex metacharacters, not a shell glob); unsupported by Codex")
    parser.add_argument("--request-id")
    parser.add_argument("--record-out", type=Path)
    parser.add_argument("--progress", action="store_true",
                        help="show PID, elapsed time and output byte counts on stderr; stdout remains result JSON")
    args = parser.parse_args(argv)

    def operation():
        from .runtime import run_task
        if args.record_out and os.path.lexists(args.record_out):
            raise FileExistsError("record output already exists")
        if args.workflow_ref:
            from .legacy import load_postgres_task
            task = load_postgres_task(args.root, {"workflow_release_ref": args.workflow_ref,
                "workflow_release_sha256": args.workflow_sha256}, database_url_env=args.release_database_url_env, schema=args.release_schema)
        else:
            task = load_selection(args.root, args.selection) if args.selection else load_task(args.root, args.task_id, args.version)
        result = run_task(args.root, task, read_json(args.input), transport=args.transport, model=args.model, effort=args.effort,
            timeout=args.run_timeout_seconds, cli_path=args.cli_path, project_directory=args.project_directory,
            native_project=args.native_project, codex_execution_mode=args.codex_execution_mode,
            material_root=args.material_root, materials=None if args.all_materials else args.material,
            read_only_dependencies=args.read_only_dependency, command_permits=args.command_permit, request_id=args.request_id,
            progress_observer=_progress_printer() if args.progress else None)
        _new_output(args.record_out, result)
        return result
    return _perform(operation)


def inspect_main(argv=None):
    parser = _parser("Read saved Runtime records without running a task.")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--test-run-record", "--record", type=Path, dest="record")
    target.add_argument("--list", action="store_true", dest="list_runs")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--task")
    parser.add_argument("--status", choices=("running", "completed", "failed", "cancelled"))
    parser.add_argument("--transport", choices=("claude_cli", "codex_cli", "antigravity_cli"))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--view", choices=("summary", "output", "log", "files", "tools"))
    args = parser.parse_args(argv)
    from .run_records import inspect_test_run_record, list_local_runs
    if args.list_runs:
        if args.root is None or args.view is not None or (args.limit is not None and args.limit < 1):
            parser.error("--list requires --root, a positive --limit, and no --view")
        return _perform(lambda: list_local_runs(args.root, task_id=args.task, status=args.status,
                                                transport=args.transport, limit=args.limit or 50))
    if any(value is not None for value in (args.root, args.task, args.status, args.transport, args.limit)):
        parser.error("--root and list filters require --list")
    return _perform(lambda: inspect_test_run_record(args.record, view=args.view or "summary"))
