"""Local run inspection, listing, and explicitly requested Attempt expiry.

A local run writes its canonical record under ``root/.runtime/runs/<run_id>/record.json``
and an identical copy inside its owned Attempt folder (``persistence="local"``;
legacy dev24 records use ``persistence="not_requested"``). Readers here inspect
single records or scan ``.runtime/runs/`` without setup, execution, repair, or
PostgreSQL access.
``discard_local_attempts`` is a separate mutating operation only when query=False;
it keeps canonical records and does not verify an archive.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from datetime import datetime, timezone

from .definitions import ordinary_path, read_json, safe_name, parse_json

TEST_RUN_INSPECTION_SCHEMA_VERSION = "runtime_test_run_inspection_v1"
TEST_RUN_INSPECTION_VIEWS = ("summary", "output", "log", "files", "tools", "launch")
_IDENTITY = ("run_id", "task_id", "task_version", "definition_sha256", "input_sha256", "workflow_release_ref", "workflow_release_sha256", "module_release_ref", "module_release_sha256",
             "execution_profile_ref", "execution_profile_sha256", "workflow_execution_id", "module_run_id",
             "attempt_id", "model", "effort", "runtime_version")


def _load(record) -> tuple[dict, str | None]:
    if isinstance(record, dict):
        return record, None
    if not isinstance(record, (str, os.PathLike)):
        raise ValueError("record must be a Test Run record object or the path of a saved record")
    path = Path(record)
    data = _read_list_record(path, None)
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16")
        else:
            text = data.decode("utf-8-sig")
        document = parse_json(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"saved Test Run record is not readable JSON: {path}") from exc
    if type(document) is not dict:
        raise ValueError(f"saved Test Run record is not a JSON object: {path}")
    return document, str(path.absolute())


def _read_list_record(path: Path, limit: int | None) -> bytes:
    """Allow atomic replacement while a Windows list reader holds the old snapshot."""
    # Keep the requested name: resolving a concurrently replaced Windows handle
    # can return its NTFS $Deleted tombstone, which must never be reopened.
    path = Path(path).absolute()
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in {0xA0000003, 0xA000000C}:
        raise ValueError("record is a symlink or junction")
    if os.name != "nt":
        with path.open("rb") as stream:
            return stream.read(-1 if limit is None else limit)
    import ctypes
    import msvcrt
    from .invocation.invocation_windows_directory_preparation import _create, _close
    # READ access; share READ/WRITE/DELETE; OPEN_EXISTING. Allow cloud hydration.
    handle = _create(str(path), 0x80000000, 7, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        _close(handle)
        raise
    try:
        body = bytearray()
        while limit is None or len(body) < limit:
            chunk = os.read(fd, 65536 if limit is None else min(65536, limit - len(body)))
            if not chunk:
                break
            body.extend(chunk)
        return bytes(body)
    finally:
        os.close(fd)


def _attempts(record: dict) -> list[dict]:
    rows = record.get("attempt_workspaces") or []
    if type(rows) is not list or any(type(row) is not dict for row in rows):
        raise ValueError("record attempt_workspaces is not a list of Attempt rows")
    return [{"attempt_id": row.get("attempt_id"), "workspace_path": row.get("workspace_path"),
             "workspace_exists": isinstance(row.get("workspace_path"), str) and Path(row["workspace_path"]).is_dir(),
             "archive_path": row.get("archive_path"),
             "archive_exists": isinstance(row.get("archive_path"), str) and Path(row["archive_path"]).is_file(),
             "sealed": row.get("sealed"), "seal_skipped_reason": row.get("seal_skipped_reason"),
             "project_directory": row.get("project_directory")} for row in rows]


def _files(folder: Path, *, attempt_id, max_entries, max_bytes, max_depth) -> list[dict]:
    """Bounded inspection of a marked Runtime workspace; links are never followed."""
    folder = ordinary_path(folder)
    try:
        marker = ordinary_path(folder / ".agent_runtime_attempt.json", root=folder)
        owner = read_json(marker)
    except (OSError, ValueError) as exc:
        raise ValueError("workspace ownership marker is missing or unreadable") from exc
    if not isinstance(owner, dict) or owner.get("attempt_id") != attempt_id:
        raise ValueError("workspace ownership differs from the selected Attempt")
    rows = []
    entries_seen, bytes_read = 0, 0

    def visit(current: Path, prefix: str, depth=0) -> None:
        nonlocal entries_seen, bytes_read
        if depth > max_depth:
            raise ValueError("files view exceeded its depth limit")
        with os.scandir(current) as entries:
            for entry in entries:
                entries_seen += 1
                if entries_seen > max_entries:
                    raise ValueError("files view exceeded its entry limit")
                relative = prefix + entry.name
                info = entry.stat(follow_symlinks=False)
                if entry.is_symlink() or getattr(info, "st_reparse_tag", 0) in {0xA0000003, 0xA000000C}:
                    rows.append({"path": relative, "kind": "link"})
                elif stat.S_ISDIR(info.st_mode):
                    visit(ordinary_path(Path(entry.path), root=folder), relative + "/", depth + 1)
                elif stat.S_ISREG(info.st_mode):
                    digest = hashlib.sha256()
                    if bytes_read + info.st_size > max_bytes:
                        raise ValueError("files view exceeded its byte limit")
                    with ordinary_path(Path(entry.path), root=folder).open("rb") as stream:
                        for block in iter(lambda: stream.read(1 << 20), b""):
                            bytes_read += len(block)
                            if bytes_read > max_bytes:
                                raise ValueError("files view exceeded its byte limit")
                            digest.update(block)
                    rows.append({"path": relative, "kind": "file", "size": info.st_size, "sha256": digest.hexdigest()})
                else:
                    rows.append({"path": relative, "kind": "special"})

    visit(folder, "")
    return sorted(rows, key=lambda row: row["path"])


def inspect_test_run_record(record, *, view: str = "summary", max_entries: int = 10000,
                            max_bytes: int = 256 * 1024 * 1024, max_depth: int = 64) -> dict:
    """Inspect a saved local run record (v0.3 ``local`` or legacy dev24 ``not_requested``).

    Args:
        record: Run record dict returned by ``run_task``, or path to a saved
            record file (``root/.runtime/runs/<run_id>/record.json`` or
            ``agent-runtime-test-run --record-out``; UTF-8 with/without BOM or
            UTF-16).
        view: ``summary`` (outcome, identity, usage, ``execution_host``,
            ``context_refs``, ``deliverables``, Attempt folders), ``output``
            (adds ``output`` and ``failure_detail``), ``log`` (adds
            ``execution_log``), ``files`` (bounded SHA-256 listing of each
            existing owned Attempt folder; links listed, never followed), or
            ``tools`` (saved v2 native facts, or derived v1 for historical records), or
            ``launch`` (saved final explicit CLI input and assembly check; None for old records).
        max_entries, max_bytes, max_depth: Positive limits for ``view="files"``.
            Exceeding any limit raises ``ValueError`` rather than returning a
            silently truncated listing.

    Returns:
        A ``runtime_test_run_inspection_v1`` dict with ``view``, ``record_path``,
        ``outcome`` (or ``no_record`` for an error document), ``persistence``,
        ``durable_history``, ``identity``, ``definition_selection``, ``attempts``,
        ``usage``, ``usage_format``, ``execution_host``, ``context_refs``,
        ``deliverables``, ``deliverable_limits``, and view-specific fields.

    Raises:
        FileNotFoundError: The saved record file is missing.
        ValueError: Unknown view, invalid limits, unreadable JSON, or unsupported record.

    Effects:
        Read-only; uses shared-delete snapshot reads on Windows and writes nothing.
    """
    if view not in TEST_RUN_INSPECTION_VIEWS:
        raise ValueError(f"view must be one of {', '.join(TEST_RUN_INSPECTION_VIEWS)}")
    if any(type(value) is not int or value < 1 for value in (max_entries, max_bytes, max_depth)):
        raise ValueError("files view limits must be positive integers")
    document, path = _load(record)
    base = {"schema_version": TEST_RUN_INSPECTION_SCHEMA_VERSION, "view": view, "record_path": path,
            "durable_history": "not_available"}
    if "status" not in document:
        if "error_type" not in document:
            raise ValueError("not a Test Run record: it has neither status nor error_type")
        return {**base, "outcome": "no_record", "persistence": "not_requested", "identity": None,
                "definition_selection": None, "attempts": [],
                "error": {key: document.get(key) for key in ("error_type", "error_code", "detail")}}
    persistence = document.get("persistence")
    if persistence not in {"not_requested", "local"}:
        raise ValueError(f"this reader covers local Test Run records (persistence not_requested), not {persistence!r}; "
                         "read persistent executions through their store's inspection repository")
    attempts = _attempts(document)
    result = {**base, "outcome": document.get("status"), "persistence": persistence,
              "identity": {name: document.get(name) for name in _IDENTITY},
              "definition_selection": document.get("definition_selection"), "attempts": attempts,
              "usage": document.get("usage"), "usage_format": document.get("usage_format")}
    result.update(execution_host=document.get("execution_host"), context_refs=document.get("context_refs"),
                  environment_selection=document.get("environment_selection"),
                  deliverables=document.get("deliverables") or [], deliverable_limits=document.get("deliverable_limits"),
                  execution_parameter_sources=document.get("execution_parameter_sources"),
                  run_timeout_seconds=document.get("run_timeout_seconds"), configuration=document.get("configuration"))
    if view == "output":
        result["output"] = document.get("output")
        result["failure_detail"] = document.get("failure_detail")
    elif view == "log":
        result["execution_log"] = document.get("execution_log")
    elif view == "files":
        for row in attempts:
            row["files"] = _files(Path(row["workspace_path"]), attempt_id=row["attempt_id"],
                max_entries=max_entries, max_bytes=max_bytes, max_depth=max_depth) if row["workspace_exists"] else None
    elif view == "tools":
        from .trace import extract_tool_trace
        result["tools"] = extract_tool_trace(document)
    elif view == "launch":
        result["launch"] = document.get("launch")
    return result


def list_local_runs(root, *, task_id=None, status=None, transport=None, limit=50,
                    max_records=10000, max_bytes=256 * 1024 * 1024) -> dict:
    """List saved runs under ``root/.runtime/runs/*/record.json`` without setup or an index.

    Returns newest matching rows ordered by parsed UTC ``started_at_utc`` then
    ``run_id``, while isolating damaged records under ``unreadable`` and
    directories lacking ``record.json`` under ``without_record``. Non-terminal
    records carrying ``lease_scope="record_lifetime"`` are observed without
    acquiring any competing lock on Windows (``lease_held``,
    ``lease_available_unknown_outcome``, or ``unknown``); older non-terminal
    records are never probed. Budgets bound total scanned entries and bytes and
    raise ``ValueError`` if exceeded.

    Returns:
        A ``runtime_local_runs_v1`` dict with ``root``, ``observed_at_utc``,
        ``scanned``, ``matched``, ``has_more``, ``runs``, ``unreadable``, and
        ``without_record``.
    """
    from .foundation.foundation_environment_setup import load_runtime_config
    from .invocation.invocation_workspace_preparation import _observe_attempt_lease, utc_now_instant
    if any(type(v) is not int or v < 1 for v in (limit, max_records, max_bytes)):
        raise ValueError("list limits must be positive integers")
    root = Path(root).resolve()
    try:
        root_info = root.stat()
    except FileNotFoundError:
        root_info = None
    if root_info is not None and not stat.S_ISDIR(root_info.st_mode):
        raise NotADirectoryError(str(root))
    folder = root / ".runtime/runs"
    rows, errors, without_record, scanned, bytes_read = [], [], [], 0, 0
    try:
        present = folder.lstat() is not None
    except FileNotFoundError:
        present = False
    if present:
        ordinary_path(folder, root=root)
        with os.scandir(folder) as entries:
            for entry in entries:
                scanned += 1
                if scanned > max_records:
                    raise ValueError("local run scan exceeded max_records")
                path = Path(entry.path) / "record.json"
                try:
                    ordinary_path(Path(entry.path), root=root)
                    if not entry.is_dir(follow_symlinks=False):
                        raise ValueError("not a run directory")
                    body = _read_list_record(path, max_bytes - bytes_read + 1)
                except FileNotFoundError:
                    without_record.append(str(path))
                    continue
                except (OSError, ValueError) as exc:
                    errors.append({"record_path": str(path), "live_state": "unreadable", "error": str(exc)})
                    continue
                bytes_read += len(body)
                if bytes_read > max_bytes:
                    raise ValueError("local run scan exceeded max_bytes")
                try:
                    record = parse_json(body)
                    if (not isinstance(record, dict) or record.get("schema_version") != "runtime_run_record_v1"
                            or record.get("run_id") != entry.name or not isinstance(record.get("status"), str)):
                        raise ValueError("not a matching local run record")
                    if any(value is not None and record.get(key) != value for key, value in
                           (("task_id", task_id), ("status", status), ("transport", transport))):
                        continue
                    row = {key: record.get(key) for key in ("run_id", "task_id", "task_version", "request_id",
                        "status", "transport", "model", "started_at_utc", "ended_at_utc")}
                    row.update(record_path=str(path), live_state="terminal" if record["status"] in _TERMINAL_STATUSES else "unknown")
                    if row["live_state"] == "unknown":
                        row["observation_reason"] = "legacy_or_unknown_lease_scope"
                        if record.get("lease_scope") == "record_lifetime":
                            try:
                                workspace_root = Path(load_runtime_config(root)["attempt_workspace_root"])
                                attempt_id = safe_name(record["attempt_id"], "attempt_id")
                                workspace = ordinary_path(workspace_root / attempt_id, root=workspace_root)
                                marker = read_json(ordinary_path(workspace / ".agent_runtime_attempt.json", root=workspace))
                                if marker.get("attempt_id") != attempt_id or marker.get("run_id") != record["run_id"]:
                                    raise ValueError("Attempt ownership mismatch")
                                state, reason = _observe_attempt_lease(workspace)
                                row["live_state"] = {"held": "lease_held", "available": "lease_available_unknown_outcome",
                                                     "unknown": "unknown"}[state]
                                row["observation_reason"] = reason
                            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                                row["observation_reason"] = "attempt_unavailable_or_ownership_unknown"
                    instant = datetime.min.replace(tzinfo=timezone.utc)
                    if row["started_at_utc"] is not None:
                        if not isinstance(row["started_at_utc"], str):
                            raise ValueError("run start time must be an ISO timestamp")
                        instant = datetime.fromisoformat(row["started_at_utc"].replace("Z", "+00:00"))
                        if instant.tzinfo is None:
                            raise ValueError("run start time lacks a timezone")
                        instant = instant.astimezone(timezone.utc)
                    rows.append((instant, row))
                except (OSError, ValueError, TypeError, OverflowError) as exc:
                    errors.append({"record_path": str(path), "live_state": "unreadable", "error": str(exc)})
    rows.sort(key=lambda item: (item[0], item[1]["run_id"]), reverse=True)
    return {"schema_version": "runtime_local_runs_v1", "root": str(root), "observed_at_utc": utc_now_instant(),
            "scanned": scanned, "matched": len(rows), "has_more": len(rows) > limit,
            "runs": [row for _, row in rows[:limit]], "unreadable": errors, "without_record": without_record}


def discard_local_attempts(root, *, retention_seconds, query=True, retention_hold=False, task_id=None,
                           max_records=10000, max_bytes=256 * 1024 * 1024):
    """Explicit expiry policy for owned Attempt files, without claiming a verified archive.

    Preview is read-only. Apply reacquires the real lease and rechecks ownership,
    stop, seal and expiry. Canonical records, definitions and project files remain.
    The caller may schedule this command; Runtime starts no background worker.
    """
    from contextlib import nullcontext
    from dataclasses import asdict
    from .archive import _overlaps, _same
    from .foundation.foundation_environment_setup import load_runtime_config
    from .invocation.invocation_workspace_preparation import (
        AttemptWorkspaceRetentionFacts, AttemptWorkspaceMaintenanceResult, _observe_attempt_lease,
        _maintain_one, _parse_utc_instant, _hold_lease, AttemptWorkspaceConflictError, utc_now_instant)
    if type(retention_seconds) is not int or retention_seconds < 1 or type(query) is not bool or type(retention_hold) is not bool:
        raise ValueError("discard needs positive retention_seconds and boolean query/hold")
    root = Path(root).resolve()
    listing = list_local_runs(root, task_id=task_id, limit=max_records, max_records=max_records, max_bytes=max_bytes)
    observed_text = utc_now_instant()
    observed = _parse_utc_instant("observed_at_utc", observed_text)
    workspace_root = Path(load_runtime_config(root)["attempt_workspace_root"]).resolve()
    outcomes, seen, refreshed_bytes = [], set(), 0
    for summary in listing["runs"]:
        try:
            body = _read_list_record(Path(summary["record_path"]), max(1, max_bytes - refreshed_bytes + 1))
            refreshed_bytes += len(body)
            if refreshed_bytes > max_bytes:
                raise ValueError("local discard refresh exceeded max_bytes")
            record = parse_json(body)
            if _same(record.get("record_path")) != _same(summary["record_path"]):
                raise ValueError("canonical record path differs")
            for row in record.get("attempt_workspaces") or []:
                attempt_id = safe_name(row["attempt_id"], "attempt_id")
                target = workspace_root / attempt_id
                if attempt_id in seen or _same(row.get("workspace_path")) != _same(target):
                    raise ValueError("duplicate or relocated Attempt")
                seen.add(attempt_id)
                if _overlaps(target, row.get("project_directory")):
                    raise ValueError("Attempt overlaps the business project")
                if not os.path.lexists(target):
                    result = AttemptWorkspaceMaintenanceResult(attempt_id, "absent")
                else:
                    ordinary_path(target, root=workspace_root)
                    state, _ = _observe_attempt_lease(target)
                    if state != "available":
                        result = AttemptWorkspaceMaintenanceResult(attempt_id, "retained",
                            ("lease_active" if state == "held" else "lease_unconfirmed",))
                    else:
                        try:
                            # Apply checks ownership under the same lease as disposal.
                            # Preview must remain non-acquiring and read-only.
                            with nullcontext() if query else _hold_lease(target):
                                ordinary_path(target, root=workspace_root)
                                marker = read_json(ordinary_path(target / ".agent_runtime_attempt.json", root=target))
                                if any(marker.get(key) != value for key, value in (
                                        ("attempt_id", attempt_id), ("run_id", record["run_id"]), ("task_id", record["task_id"]))):
                                    raise ValueError("Attempt marker does not match this run")
                                facts = AttemptWorkspaceRetentionFacts(record.get("status") in _TERMINAL_STATUSES,
                                    (record.get("process") or {}).get("stop_confirmed") is True, False, retention_hold)
                                result = _maintain_one(target, attempt_id, facts, retention_seconds, observed,
                                    "query" if query else "cleanup", discard_unarchived=True)
                        except AttemptWorkspaceConflictError:
                            result = AttemptWorkspaceMaintenanceResult(attempt_id, "retained", ("lease_active",))
                outcomes.append({"run_id": record["run_id"], "workspace_path": str(target), **asdict(result)})
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            listing["unreadable"].append({"record_path": summary["record_path"], "error": str(exc)})
    return {"schema_version": "runtime_local_discard_v1", "policy": "discard_after_retention",
            "intent": "query" if query else "discard", "retention_seconds": retention_seconds,
            "observed_at_utc": observed_text, "archive_check": "not_performed", "attempts": outcomes,
            "unreadable": listing["unreadable"], "without_record": listing["without_record"],
            "status": "failed" if listing["unreadable"] or any(row["outcome"] == "deletion_failed" for row in outcomes) else "completed"}


__all__ = ["TEST_RUN_INSPECTION_SCHEMA_VERSION", "TEST_RUN_INSPECTION_VIEWS", "inspect_test_run_record", "list_local_runs", "discard_local_attempts"]


_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})


def _process_stop_confirmed(attempt):
    log = attempt.get("provider_log") or {}
    if "stop_confirmed" in log:
        return log["stop_confirmed"] is True
    return not (log.get("cleanup_error") or "_cleanup_failed" in json.dumps(attempt.get("failure_detail"), default=str))
