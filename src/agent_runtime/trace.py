"""Read-only, bounded projections of native CLI logs. No execution or persistent index."""
from __future__ import annotations

import base64
import binascii
from collections import Counter
import json
import math


def _text(value):
    return value[:240] if isinstance(value, str) and value else None


def _category(name):
    if name.startswith("mcp__") or name == "mcp_tool_call":
        return "mcp"
    if name in {"Bash", "PowerShell", "run_command", "command_status", "command_execution"}:
        return "shell"
    if name in {"Read", "Grep", "Glob", "view_file", "read_file", "grep_search", "list_dir"}:
        return "file_read"
    if name in {"Write", "Edit", "write_file", "write_to_file", "replace_file_content", "file_change"}:
        return "file_write"
    if name == "Skill":
        return "skill"
    if name in {"StructuredOutput", "finish"}:
        return "structured_output"
    return "other"


def _target(arguments):
    if isinstance(arguments, dict):
        for key in ("command", "CommandLine", "file_path", "path", "Path", "AbsolutePath", "TargetFile", "skill"):
            if isinstance(arguments.get(key), str):
                return _text(arguments[key])
    return None


def extract_tool_trace(record, *, max_bytes=64 * 1024 * 1024, max_events=100000) -> dict:
    """Read the saved v2 projection, or derive the unchanged v1 view for historical records.

    A present but invalid/unknown snapshot is rejected, never replaced by decoded
    raw streams. Bounds reject an oversized saved view rather than reinterpreting
    it. Returned data is a copy; reading never modifies the record.
    """
    from .definitions import json_bytes
    from .run_records import _load
    record, _ = _load(record)
    if any(type(value) is not int or value < 1 for value in (max_bytes, max_events)):
        raise ValueError("trace limits must be positive integers")
    if "tool_trace" not in record:
        return _extract_legacy_tool_trace(record, max_bytes=max_bytes, max_events=max_events)
    value = record["tool_trace"]
    if (not isinstance(value, dict) or value.get("schema_version") != "runtime_tool_trace_v2"
            or any(not isinstance(value.get(name), list) or any(not isinstance(row, dict) for row in value[name])
                   for name in ("calls", "attempts", "diagnostics", "denied_actions"))
            or any(type(value.get(name)) is not bool for name in ("truncated", "interpretation_incomplete"))
            or type(value.get("parse_warnings")) is not int or value["parse_warnings"] < 0 or not isinstance(value.get("summary"), dict)
            or type(value.get("events_read")) is not int or value["events_read"] < 0):
        raise ValueError("saved tool_trace is invalid or has an unsupported schema")
    if any(not isinstance(row.get("request"), dict) or row["request"].get("state") not in {
            "available", "redacted", "unreported", "unreadable", "withheld"}
            or not {"state", "value", "redactions", "reason"} <= row["request"].keys()
            or row.get("association") not in {"identified", "unidentified", "conflict"}
            or not isinstance(row.get("sources"), list) for row in value["calls"]):
        raise ValueError("saved tool_trace contains an invalid call")
    if any(not isinstance(row.get("capture"), dict) or any(not isinstance(row.get(name), list)
            for name in ("initializations", "model_observations", "usage_events")) for row in value["attempts"]):
        raise ValueError("saved tool_trace contains an invalid attempt")
    body = json_bytes(value)
    if len(body) > max_bytes or value["events_read"] > max_events:
        raise ValueError("saved tool_trace exceeds the requested read limits")
    return json.loads(body)


def _extract_legacy_tool_trace(record, *, max_bytes=64 * 1024 * 1024, max_events=100000) -> dict:
    """Derive a read-only ``runtime_tool_trace_v1`` summary from captured native CLI streams.

    Produces one deduplicated row per observed native call ID scoped to its
    Attempt and session (Claude ``tool_use``/``tool_result``, Codex
    ``item.started``/``item.completed``, Antigravity ``step_update``). Unobserved
    results, exit codes, and durations remain ``None``/unknown; generic tool
    errors are never labeled as permission denials without a native denial
    field. Provider diagnostics and native ``denied_actions`` are listed
    separately.

    Args:
        record: Saved local run record dict or file path.
        max_bytes: Maximum decoded stdout bytes to scan across Attempts (default 64 MiB).
        max_events: Maximum stdout lines to scan across Attempts (default 100,000).

    Returns:
        A ``runtime_tool_trace_v1`` dict with ``calls``, ``denied_actions``,
        ``diagnostics``, ``parse_warnings``, ``truncated``, ``attempts``
        (per-Attempt capture facts), ``interpretation_incomplete``, and ``summary``.

    Effects:
        Read-only; never executes a provider or modifies stored logs or records.
        Summaries may include private commands or file paths and are never emitted
        to live ``--progress`` output.
    """
    from .run_records import _load
    record, _ = _load(record)
    if any(type(v) is not int or v < 1 for v in (max_bytes, max_events)):
        raise ValueError("trace limits must be positive integers")
    execution_log = record.get("execution_log") or {}
    if not isinstance(execution_log, dict):
        raise ValueError("execution_log must be an object")
    attempts = execution_log.get("attempts") or []
    if not isinstance(attempts, list):
        raise ValueError("execution log attempts must be a list")
    calls, denials, diagnostics, coverage = [], [], [], []
    warning_count, bytes_read, lines_seen = 0, 0, 0
    truncated = False
    for index, attempt in enumerate(attempts):
        if not isinstance(attempt, dict):
            warning_count += 1
            continue
        log = attempt.get("provider_log") or {}
        if not isinstance(log, dict):
            warning_count += 1
            continue
        transport = log.get("transport") or record.get("transport")
        attempt_id = attempt.get("attempt_id")
        source = {"attempt_id": attempt_id, "transport": transport, "capture": "missing", "parsed_lines": 0}
        coverage.append(source)
        if transport not in {"claude_cli", "codex_cli", "antigravity_cli"}:
            source["capture"] = "unsupported_transport"
            continue
        try:
            stream = (log.get("raw_streams") or {}).get("stdout") or {}
            encoded = stream.get("data")
            if isinstance(encoded, str):
                if stream.get("encoding") != "base64":
                    raise ValueError("unsupported raw stream encoding")
                if len(encoded) > ((max_bytes - bytes_read + 2) // 3) * 4:
                    source["capture"] = "raw_bytes_truncated"
                    truncated = True
                    break
                raw = base64.b64decode(encoded, validate=True)
                source["capture"] = "raw_bytes"
            elif isinstance(log.get("stdout"), str):
                raw = log["stdout"].encode("utf-8")
                source["capture"] = "legacy_text"
            else:
                continue
        except (ValueError, TypeError, AttributeError, binascii.Error):
            warning_count += 1
            source["capture"] = "invalid_stream"
            continue
        bytes_read += len(raw)
        if bytes_read > max_bytes:
            source["capture"] += "_truncated"
            truncated = True
            break
        source["streams_closed"] = log.get("output_streams_closed")
        pending, denied_seen = {}, set()

        def row(key, name, line, *, session=None, observed=False, arguments=None):
            nonlocal warning_count
            if session is not None and not isinstance(session, str):
                warning_count += 1
                session = None
            if not isinstance(key, (str, int)) or isinstance(key, bool) or key == "":
                warning_count += 1
                native_id, key = None, ("missing", line)
            else:
                native_id = key = str(key)
            identity = (session, key)
            if identity not in pending:
                item = {"attempt_id": attempt_id, "attempt_index": index, "call_id": native_id,
                        "session_id": session, "tool_name": name, "category": _category(name),
                        "target_summary": _target(arguments), "status": "unknown", "is_error": None,
                        "exit_code": None, "duration_seconds": None, "error_summary": None,
                        "call_observed": observed, "first_line": line, "last_line": line}
                pending[identity] = item
                calls.append(item)
            item = pending[identity]
            if name != "unknown":
                item.update(tool_name=name, category=_category(name))
            item["call_observed"] |= observed
            item["target_summary"] = item["target_summary"] or _target(arguments)
            item["last_line"] = line
            return item

        def add_denials(entries):
            nonlocal warning_count
            if entries is None:
                return
            if not isinstance(entries, list):
                warning_count += 1
                return
            if not entries:
                return
            signature = json.dumps(entries, sort_keys=True)
            if signature in denied_seen:
                warning_count += 1
                return
            denied_seen.add(signature)
            for denied in entries:
                if not isinstance(denied, dict):
                    warning_count += 1
                    continue
                projected = {key: denied.get(key) for key in ("action", "display_name", "tool_name", "tool_use_id")
                             if isinstance(denied.get(key), str)}
                denials.append({"attempt_id": attempt_id, "attempt_index": index, **projected})

        for line_number, line in enumerate(raw.splitlines(), 1):
            lines_seen += 1
            if lines_seen > max_events:
                truncated = True
                break
            if not line.strip():
                continue
            try:
                event = json.loads(line.decode("utf-8"))
                if not isinstance(event, dict):
                    raise ValueError("non-object event")
                source["parsed_lines"] += 1
                if transport == "claude_cli":
                    if event.get("type") == "result":
                        add_denials(event.get("permission_denials", []))
                    message = event.get("message") or {}
                    blocks = message.get("content") or []
                    if not isinstance(blocks, list):
                        continue
                    for block in blocks:
                        if not isinstance(block, dict):
                            continue
                        if block.get("type") == "tool_use":
                            item = row(block.get("id"), block.get("name") or "unknown", line_number,
                                       session=event.get("session_id"), observed=True, arguments=block.get("input"))
                            if item["status"] == "unknown":
                                item["status"] = "started"
                        elif block.get("type") == "tool_result":
                            item = row(block.get("tool_use_id"), "unknown", line_number, session=event.get("session_id"))
                            error = block.get("is_error")
                            item.update(status="failed" if error is True else "returned",
                                        is_error=error if type(error) is bool else None)
                elif transport == "codex_cli" and event.get("type") in {"error", "turn.failed"}:
                    error = event.get("error")
                    message = event.get("message") or (error.get("message") if isinstance(error, dict) else error)
                    diagnostics.append({"attempt_id": attempt_id, "attempt_index": index, "line": line_number,
                                        "kind": event["type"], "message": _text(message)})
                elif transport == "codex_cli" and event.get("type") in {"item.started", "item.completed"}:
                    native = event.get("item") or {}
                    kind = native.get("type")
                    if kind == "error":
                        diagnostics.append({"attempt_id": attempt_id, "attempt_index": index, "line": line_number,
                                            "kind": kind, "message": _text(native.get("message"))})
                        continue
                    if kind in {"agent_message", "reasoning"}:
                        continue
                    if kind not in {"command_execution", "mcp_tool_call", "file_change", "web_search"}:
                        warning_count += 1
                        continue
                    item = row(native.get("id"), kind, line_number, observed=True, arguments=native)
                    if kind == "mcp_tool_call":
                        item["target_summary"] = _text(".".join(value for value in
                            (native.get("server"), native.get("tool")) if isinstance(value, str) and value))
                    elif kind == "file_change" and isinstance(native.get("changes"), list):
                        item["target_summary"] = _text(", ".join(change["path"] for change in native["changes"]
                            if isinstance(change, dict) and isinstance(change.get("path"), str)))
                    if event["type"] == "item.completed":
                        code = native.get("exit_code")
                        item["exit_code"] = code if type(code) is int else None
                        error = native.get("error")
                        failed = native.get("status") == "failed" or bool(error) or (type(code) is int and code != 0)
                        item.update(status="failed" if failed else "completed" if native.get("status") == "completed" else "returned",
                                    is_error=True if failed else False if native.get("status") == "completed" else None)
                        item["error_summary"] = _text(error.get("message") if isinstance(error, dict) else error)
                    elif item["status"] == "unknown":
                        item["status"] = "started"
                elif transport == "antigravity_cli":
                    if event.get("event") == "result":
                        add_denials((event.get("result") or {}).get("denied_actions", []))
                    step = event.get("step_update") or {}
                    if step.get("step_type") != "tool":
                        continue
                    info = step.get("tool_info") or {}
                    item = row(step.get("step_index"), step.get("tool_name") or info.get("name") or "unknown",
                               line_number, session=step.get("conversation_id"), observed=True, arguments=info.get("parameters"))
                    state = step.get("state")
                    if state in {"DONE", "ERROR"}:
                        item.update(status="failed" if state == "ERROR" else "completed", is_error=state == "ERROR")
                        duration = step.get("duration_seconds")
                        if type(duration) in (int, float) and math.isfinite(duration) and duration >= 0:
                            item["duration_seconds"] = duration
                        error = info.get("error")
                        item["error_summary"] = _text(error.get("message") if isinstance(error, dict) else error)
                    elif item["status"] == "unknown":
                        item["status"] = "started"
            except (ValueError, TypeError, KeyError, AttributeError):
                warning_count += 1
        if truncated:
            break
    return {"schema_version": "runtime_tool_trace_v1", "calls": calls, "denied_actions": denials, "diagnostics": diagnostics,
            "parse_warnings": warning_count, "truncated": truncated, "attempts": coverage,
            "interpretation_incomplete": bool(warning_count or truncated or not coverage or
                any(source["capture"] != "raw_bytes" or not source["parsed_lines"] or
                    source.get("streams_closed") is not True for source in coverage) or
                any(not item["call_observed"] or item["status"] in {"unknown", "started"} for item in calls)),
            "summary": {"total_calls": len(calls), "error_calls": sum(item["is_error"] is True for item in calls),
                        "unresolved_calls": sum(item["status"] in {"unknown", "started"} for item in calls),
                        "denied_action_entries": len(denials), "by_category": dict(Counter(item["category"] for item in calls))}}
