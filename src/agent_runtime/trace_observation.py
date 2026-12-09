"""Persistable, bounded native execution facts. No policy, retries, or host discovery."""
from __future__ import annotations

import base64
import binascii
from collections import Counter
import math
import re

from .definitions import digest, json_bytes, parse_json
from .launch import _credential_argument, _ENV_REFERENCE, _key, _marks, _REDACTED, _SECRET_KEYS
from .trace import _category, _target

SCHEMA = "runtime_tool_trace_v2"
_MISSING = object()
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]+")
_SECRET_TEXT = re.compile(r'''(?i)(\b(?:authorization|api[-_]key|access[-_]token|token|password|secret|cookie)["']?\s*[:=]\s*(?:Bearer\s+|Basic\s+)?)("[^"]*"|'[^']*'|[^\s,;]+)''')
_SECRET_FLAG = re.compile(r'''(?i)(--(?:api[-_]key|access[-_]token|token|password|secret)\s+)("[^"]*"|'[^']*'|[^\s;]+)''')


def _safe(value, depth=0):
    if depth > 32:
        raise ValueError("value nesting limit")
    if isinstance(value, dict):
        return {key: _REDACTED if _key(key) in _SECRET_KEYS else _safe(item, depth + 1)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_REDACTED if i and isinstance(value[i - 1], str) and value[i - 1].startswith("--")
                and _key(value[i - 1][2:]) in _SECRET_KEYS else _safe(item, depth + 1)
                for i, item in enumerate(value)]
    if isinstance(value, str):
        def replace(match):
            token = match.group(2).strip("\"'")
            return match.group(0) if _ENV_REFERENCE.fullmatch(token) else match.group(1) + _REDACTED
        text = _URL.sub(lambda m: _credential_argument(m.group(0)), value)
        return _SECRET_FLAG.sub(replace, _SECRET_TEXT.sub(replace, text))
    return value


def _readable(value=_MISSING, *, text=False, limit=256 * 1024):
    result = {"state": "unreported", "value": None, "redactions": [], "reason": None}
    if value is _MISSING:
        return result
    try:
        body = json_bytes(value)
        if len(body) > limit or (isinstance(value, str) and not text):
            return {**result, "state": "withheld", "reason": "size_limit" if len(body) > limit else "opaque_request",
                    "redactions": [{"path": "", "sha256": digest(body)}]}
        safe = _safe(value)
        marks = _marks(value, safe, "")
        return {**result, "state": "redacted" if marks else "available", "value": safe, "redactions": marks}
    except (ValueError, TypeError, RecursionError):
        return {**result, "state": "unreadable", "reason": "invalid_json_value"}


def _name(value):
    return value if isinstance(value, str) and 0 < len(value) <= 512 else None


def _source(stream, line, pointer=None):
    return {"stream": stream, "line": line, "pointer": pointer}


def _empty():
    return {"schema_version": SCHEMA, "calls": [], "denied_actions": [], "diagnostics": [], "attempts": [],
            "parse_warnings": 0, "truncated": False, "interpretation_incomplete": True, "events_read": 0, "bytes_read": 0,
            "summary": {"total_calls": 0, "error_calls": 0, "unresolved_calls": 0,
                        "denied_action_entries": 0, "by_category": {}}}


def failed_tool_trace(error_type):
    """A projection failure must never replace the process's actual result."""
    result = _empty()
    result["parse_warnings"] = 1
    result["diagnostics"] = [{"attempt_index": None, "attempt_id": None, "session_id": None, "source": None,
        "kind": "projection_error", "code": error_type, "native_type": None, "message": None,
        "message_state": "unreadable", "redactions": [], "reason": "projection_failed",
        "http_status": None, "retry_after": None, "reset_at": None, "details": None}]
    return result


class _Projection:
    def __init__(self, max_bytes, max_events):
        self.result = _empty()
        self.max_bytes, self.max_events = max_bytes, max_events
        self.bytes_read = self.events_read = 0
        self.index = self.attempt_id = self.session = None
        self.pending, self.conflicts, self.requests, self.results = {}, set(), {}, {}

    def diagnostic(self, kind, message, source, fields=None, *, warning=False):
        fields = fields if isinstance(fields, dict) else {}
        readable = _readable(message, text=True, limit=16 * 1024)
        if warning or readable["state"] in {"unreadable", "withheld"}:
            self.result["parse_warnings"] += 1
        def scalar(*names):
            for name in names:
                if name in fields and type(fields[name]) in (str, int, float, bool, type(None)):
                    return _safe(fields[name])
            return None
        details = {key: value for key, value in fields.items() if key in {
            "status", "rate_limit_type", "rateLimitType", "utilization", "overageStatus", "overageDisabledReason"}}
        self.result["diagnostics"].append({"attempt_index": self.index, "attempt_id": self.attempt_id,
            "session_id": self.session, "source": source, "kind": kind, "code": scalar("code"),
            "native_type": scalar("type"), "message": readable["value"], "message_state": readable["state"],
            "redactions": readable["redactions"], "reason": readable["reason"],
            "http_status": scalar("http_status", "status_code", "api_error_status"),
            "retry_after": scalar("retry_after", "retryAfter"), "reset_at": scalar("reset_at", "resetAt", "resetsAt"),
            "details": _safe(details) if details else None})

    def issue(self, kind, source):
        self.diagnostic(kind, _MISSING, source, warning=True)

    def stream(self, log, name):
        facts = {"origin": "missing", "byte_count": None, "inspected_bytes": 0}
        raw_streams = log.get("raw_streams")
        native = raw_streams.get(name) if isinstance(raw_streams, dict) else None
        try:
            if native is not None:
                if not isinstance(native, dict) or native.get("encoding") != "base64" or not isinstance(native.get("data"), str):
                    raise ValueError("invalid stream")
                encoded = native["data"]
                remaining = max(0, self.max_bytes - self.bytes_read)
                limit = ((remaining + 2) // 3) * 4
                partial = len(encoded) > limit
                raw = base64.b64decode(encoded[:limit] if partial else encoded, validate=True)
                facts["origin"] = "raw_bytes"
                if not partial:
                    facts["byte_count"] = len(raw)
            elif isinstance(log.get(name), str):
                raw = log[name].encode("utf-8")
                facts.update(origin="legacy_text", byte_count=len(raw))
                partial = False
            else:
                return b"", facts
        except (ValueError, TypeError, UnicodeError, binascii.Error):
            facts["origin"] = "invalid"
            self.issue("invalid_stream", _source(name, None))
            return b"", facts
        remaining = max(0, self.max_bytes - self.bytes_read)
        consumed = min(len(raw), remaining)
        if partial or len(raw) > remaining:
            self.result["truncated"] = True
            # Never parse an artificial last-line fragment as a complete event.
            raw = raw[:remaining]
            raw = raw[:raw.rfind(b"\n") + 1]
        facts["inspected_bytes"] = consumed
        self.bytes_read += consumed
        return raw, facts

    def call(self, key, name, source, *, request=_MISSING, observed=True, server=None, tool=None,
             status=None, is_error=None, exit_code=None, error=None, duration=None):
        native_id = str(key) if type(key) is int else _name(key)
        name = _name(name) or "unknown"
        identity = (self.session, native_id)
        identified = self.session is not None and native_id is not None
        prior = self.pending.get(identity) if identified else None
        try:
            signature = digest(json_bytes(request)) if request is not _MISSING else None
        except (ValueError, TypeError, RecursionError):
            signature = None
        completion = (status, is_error, exit_code) if status in {"returned", "completed", "failed"} else None
        conflict = identity in self.conflicts if identified else False
        if prior is not None and (conflict or
                (name != "unknown" and prior["tool_name"] != "unknown" and name != prior["tool_name"]) or
                (signature is not None and self.requests.get(identity) not in (None, signature)) or
                (completion and self.results.get(identity) not in (None, completion)) or
                (server is not None and prior["mcp_server"] not in (None, server)) or
                (tool is not None and prior["mcp_tool"] not in (None, tool))):
            prior["association"] = "conflict"
            self.conflicts.add(identity)
            self.issue("call_identity_conflict", source)
            conflict, prior = True, None
        if prior is None:
            item = {"attempt_index": self.index, "attempt_id": self.attempt_id, "session_id": self.session,
                "call_id": native_id, "association": "conflict" if conflict else "identified" if identified else "unidentified",
                "tool_name": name, "mcp_server": server, "mcp_tool": tool, "category": _category(name),
                "request": _readable(), "sources": [], "target_summary": None, "status": "unknown", "is_error": None,
                "exit_code": None, "duration_seconds": None, "error_summary": None, "call_observed": False,
                "first_line": source["line"], "last_line": source["line"]}
            self.result["calls"].append(item)
            if identified and not conflict:
                self.pending[identity] = item
        else:
            item = prior
        if name != "unknown":
            item.update(tool_name=name, category=_category(name))
        if request is not _MISSING:
            item["request"] = _readable(request)
            item["target_summary"] = _target(item["request"]["value"])
            if identified and not conflict:
                self.requests[identity] = signature
        item["mcp_server"] = item["mcp_server"] or server
        item["mcp_tool"] = item["mcp_tool"] or tool
        if item["target_summary"] is None and item["mcp_server"] and item["mcp_tool"]:
            item["target_summary"] = (item["mcp_server"] + "." + item["mcp_tool"])[:240]
        item["call_observed"] |= observed
        item["sources"].append(source)
        item["last_line"] = source["line"]
        if status and (status != "started" or item["status"] == "unknown"):
            item["status"] = status
        if type(is_error) is bool:
            item["is_error"] = is_error
        if type(exit_code) is int:
            item["exit_code"] = exit_code
        if type(duration) in (int, float) and math.isfinite(duration) and duration >= 0:
            item["duration_seconds"] = duration
        if error is not None:
            readable = _readable(error, text=True, limit=16 * 1024)
            item["error_summary"] = readable["value"][:240] if isinstance(readable["value"], str) else None
            self.diagnostic("tool_error", error, source)
        if identified and not conflict and completion:
            self.results[identity] = completion

    def initialization(self, event, attempt, source):
        row = {"session_id": self.session, "source": source, "model": _name(event.get("model")), "redactions": []}
        for key in ("tools", "mcp_servers", "skills", "plugins"):
            value = event.get(key)
            if value is not None and not isinstance(value, list):
                self.issue("invalid_init_field", {**source, "pointer": source["pointer"] + "/" + key})
                value = None
            safe = _readable(value)
            row[key] = safe["value"]
            row["redactions"].extend({**mark, "path": "/" + key + mark["path"]} for mark in safe["redactions"])
            if safe["state"] not in {"available", "redacted"}:
                self.issue("unreadable_init_field", source)
        attempt["initializations"].append(row)
        self.model(event.get("model"), attempt, {**source, "pointer": source["pointer"] + "/model"})

    def model(self, value, attempt, source):
        if _name(value):
            attempt["model_observations"].append({"session_id": self.session, "model": value, "source": source})
        elif value is not None:
            self.issue("invalid_model_observation", source)

    def usage(self, event, attempt, source):
        if not any(key in event for key in ("usage", "modelUsage")):
            return
        row = {"session_id": self.session, "source": source, "redactions": []}
        for original, target in (("usage", "usage"), ("modelUsage", "model_usage")):
            value = event.get(original)
            if value is not None and not isinstance(value, dict):
                self.issue("invalid_usage_object", source)
                value = None
            safe = _readable(value)
            row[target] = safe["value"]
            row["redactions"].extend({**mark, "path": "/" + target + mark["path"]} for mark in safe["redactions"])
            if safe["state"] not in {"available", "redacted"}:
                self.issue("unreadable_usage", source)
        attempt["usage_events"].append(row)

    def denials(self, entries, source):
        if not isinstance(entries, list):
            self.issue("invalid_denials", source)
            return
        for entry in entries:
            if not isinstance(entry, dict):
                self.issue("invalid_denial", source)
                continue
            self.result["denied_actions"].append({"attempt_index": self.index, "attempt_id": self.attempt_id,
                "session_id": self.session, "source": source, **{key: _name(entry.get(key)) for key in
                ("action", "display_name", "tool_name", "tool_use_id")}})

    def claude(self, event, attempt, source):
        # Claude attaches the session to each event; never borrow another event's identity.
        self.session = _name(event.get("session_id"))
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            self.initialization(event, attempt, source)
        elif kind in {"assistant", "user"}:
            message = event.get("message") or {}
            if not isinstance(message, dict) or not isinstance(message.get("content", []), list):
                self.issue("invalid_message", source)
                return
            self.model(message.get("model"), attempt, {**source, "pointer": "/message/model"})
            for index, block in enumerate(message.get("content", [])):
                if not isinstance(block, dict):
                    self.issue("invalid_message_block", source)
                    continue
                position = {**source, "pointer": f"/message/content/{index}"}
                if block.get("type") == "tool_use":
                    name = _name(block.get("name")) or "unknown"
                    server = tool = None
                    if name.startswith("mcp__"):
                        parts = name[5:].split("__")
                        if len(parts) == 2 and all(parts):
                            server, tool = parts
                        else:
                            self.issue("ambiguous_mcp_name", position)
                    self.call(block.get("id"), name, position, request=block.get("input", _MISSING),
                              status="started", server=server, tool=tool)
                elif block.get("type") == "tool_result":
                    error = block.get("is_error")
                    if error is not None and type(error) is not bool:
                        self.issue("invalid_tool_result_flag", position)
                    self.call(block.get("tool_use_id"), "unknown", position, observed=False,
                        status="failed" if error is True else "returned", is_error=error,
                        error=block.get("content") if error is True else None)
                elif block.get("type") not in {"text", "thinking", "redacted_thinking", "image"}:
                    self.issue("unknown_message_block", position)
        elif kind == "result":
            self.usage(event, attempt, source)
            if "permission_denials" in event:
                self.denials(event["permission_denials"], source)
            if event.get("is_error") is True or event.get("subtype") != "success":
                self.diagnostic("result", event.get("result", event.get("error", _MISSING)), source, event)
                errors = event.get("errors") or []
                if not isinstance(errors, list):
                    self.issue("invalid_error_list", source)
                    self.diagnostic("result_error", errors, {**source, "pointer": "/errors"}, event)
                    errors = []
                for index, error in enumerate(errors):
                    self.diagnostic("result_error", error, {**source, "pointer": f"/errors/{index}"}, event)
        elif kind in {"error", "rate_limit_event"}:
            fields = event.get("error") if kind == "error" else event.get("rate_limit_info")
            fields = fields if isinstance(fields, dict) else event
            self.diagnostic(kind, fields.get("message", event.get("message", event.get("error", _MISSING))), source, fields)
        elif kind == "system" and event.get("subtype") in {"status", "compact_boundary", "hook_started", "hook_progress", "hook_response", "task_started", "task_progress", "task_notification", "local_command_output"}:
            pass
        elif kind not in {"tool_progress", "tool_use_summary", "auth_status", "prompt_suggestion"}:
            self.issue("unknown_event", source)

    def codex(self, event, attempt, source):
        kind = event.get("type")
        self.session = self.thread
        if "thread_id" in event:
            self.session = _name(event["thread_id"])
            if self.session is None:
                self.issue("invalid_thread_id", source)
        if kind == "thread.started":
            self.session = _name(event.get("thread_id"))
            self.thread = self.session
            if self.session is None:
                self.issue("missing_thread_id", source)
            self.model(event.get("model"), attempt, {**source, "pointer": "/model"})
        elif kind in {"turn.completed", "turn.failed", "error"}:
            self.usage(event, attempt, source)
            if kind != "turn.completed":
                error = event.get("error")
                fields = error if isinstance(error, dict) else event
                self.diagnostic(kind, fields.get("message", error if isinstance(error, str) else _MISSING), source, fields)
        elif kind in {"item.started", "item.completed"}:
            item = event.get("item") or {}
            category = item.get("type")
            if category == "error":
                self.diagnostic("item.error", item.get("message", _MISSING), source, item)
                return
            if category in {"agent_message", "reasoning"}:
                self.model(item.get("model"), attempt, {**source, "pointer": "/item/model"})
                return
            if category not in {"mcp_tool_call", "command_execution", "file_change", "web_search"}:
                self.issue("unknown_item", source)
                return
            request = item.get("arguments", _MISSING) if category == "mcp_tool_call" else (
                {"command": item["command"]} if category == "command_execution" and "command" in item else
                {"changes": item["changes"]} if category == "file_change" and "changes" in item else
                {"query": item["query"]} if category == "web_search" and "query" in item else _MISSING)
            error, code = item.get("error"), item.get("exit_code")
            failed = item.get("status") == "failed" or bool(error) or (type(code) is int and code != 0)
            completed = kind == "item.completed"
            self.call(item.get("id"), category, {**source, "pointer": "/item"}, request=request,
                server=_name(item.get("server")), tool=_name(item.get("tool")),
                status=("failed" if failed else "completed" if item.get("status") == "completed" else "returned") if completed else "started",
                is_error=(True if failed else False if item.get("status") == "completed" else None) if completed else None,
                exit_code=code if completed else None, error=error.get("message") if isinstance(error, dict) else error)
        elif kind != "turn.started":
            self.issue("unknown_event", source)

    def agy(self, event, attempt, source):
        kind = event.get("event")
        if kind == "init":
            initial = event.get("init") or {}
            self.session = _name(initial.get("conversation_id"))
            self.initialization(initial, attempt, {**source, "pointer": "/init"})
        elif kind == "result":
            result = event.get("result") or {}
            self.usage(result, attempt, {**source, "pointer": "/result"})
            if "denied_actions" in result:
                self.denials(result["denied_actions"], source)
            if result.get("status") != "SUCCESS":
                self.diagnostic("result", result.get("error", _MISSING), source, result)
        elif kind == "step_update":
            step = event.get("step_update") or {}
            if step.get("step_type") != "tool":
                return
            self.session = _name(step.get("conversation_id"))
            info = step.get("tool_info") or {}
            state = step.get("state")
            self.call(step.get("step_index"), step.get("tool_name") or info.get("name"),
                {**source, "pointer": "/step_update"}, request=info.get("parameters", _MISSING),
                status="failed" if state == "ERROR" else "completed" if state == "DONE" else "started",
                is_error=state == "ERROR" if state in {"ERROR", "DONE"} else None,
                duration=step.get("duration_seconds"), error=info.get("error"))
        else:
            self.issue("unknown_event", source)

    def project(self, record):
        attempts = (record.get("execution_log") or {}).get("attempts") or []
        for index, attempt in enumerate(attempts):
            if index >= self.max_events:
                self.result["truncated"] = True
                break
            self.index, self.session, self.thread = index, None, None
            self.attempt_id = _name(attempt.get("attempt_id"))
            self.pending, self.conflicts, self.requests, self.results = {}, set(), {}, {}
            log = attempt.get("provider_log") or {}
            transport = log.get("transport") or record.get("transport")
            row = {"attempt_index": index, "attempt_id": self.attempt_id, "transport": transport,
                "capture": {"byte_capture_exact": log.get("byte_capture_exact"), "output_streams_closed": log.get("output_streams_closed")},
                "parsed_lines": 0, "initializations": [], "model_observations": [], "usage_events": []}
            self.result["attempts"].append(row)
            handler = {"claude_cli": self.claude, "codex_cli": self.codex, "antigravity_cli": self.agy}.get(transport)
            if handler is None:
                self.issue("unsupported_transport", None)
            for stream in ("stdout", "stderr"):
                if stream == "stderr":
                    self.session = None  # Unframed stderr has no reliable session identity.
                raw, row["capture"][stream] = self.stream(log, stream)
                for line_number, line in enumerate(raw.splitlines(), 1):
                    if self.events_read >= self.max_events:
                        self.result["truncated"] = True
                        break
                    self.events_read += 1
                    if not line.strip():
                        continue
                    source = _source(stream, line_number, "" if stream == "stdout" else None)
                    if stream == "stderr":
                        try:
                            message = line.decode("utf-8")
                        except UnicodeError:
                            self.issue("invalid_stderr_encoding", source)
                            continue
                        self.diagnostic("stderr", message, source)
                        continue
                    try:
                        text = line.decode("utf-8")
                    except UnicodeError:
                        self.issue("invalid_stdout_encoding", source)
                        continue
                    try:
                        event = parse_json(text)
                        if not isinstance(event, dict):
                            raise ValueError("non-object event")
                        row["parsed_lines"] += 1
                        if handler:
                            handler(event, row, source)
                    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                        self.diagnostic("invalid_stdout_event", text, source, warning=True)
        calls = self.result["calls"]
        self.result.update(events_read=self.events_read, bytes_read=self.bytes_read)
        self.result["interpretation_incomplete"] = bool(self.result["parse_warnings"] or self.result["truncated"] or not attempts or
            any(not a["parsed_lines"] or a["capture"].get("byte_capture_exact") is not True or a["capture"].get("output_streams_closed") is not True or
                any(a["capture"][s]["origin"] != "raw_bytes" for s in ("stdout", "stderr")) for a in self.result["attempts"]) or
            any(c["association"] != "identified" or not c["call_observed"] or c["status"] in {"unknown", "started"} or
                c["request"]["state"] in {"unreported", "unreadable", "withheld"} for c in calls))
        self.result["summary"] = {"total_calls": len(calls), "error_calls": sum(c["is_error"] is True for c in calls),
            "unresolved_calls": sum(c["status"] in {"unknown", "started"} or c["association"] != "identified" for c in calls),
            "denied_action_entries": len(self.result["denied_actions"]), "by_category": dict(Counter(c["category"] for c in calls))}
        return self.result


def build_tool_trace(record, *, max_bytes=64 * 1024 * 1024, max_events=100000):
    """Capture v2 once at run finalization. Failures remain explicit and never change execution status."""
    if any(type(value) is not int or value < 1 for value in (max_bytes, max_events)):
        raise ValueError("trace limits must be positive integers")
    try:
        result = _Projection(max_bytes, max_events).project(record)
        return result if len(json_bytes(result)) <= 64 * 1024 * 1024 else failed_tool_trace("ProjectionSizeLimit")
    except (Exception, KeyboardInterrupt) as exc:
        return failed_tool_trace(type(exc).__name__)
