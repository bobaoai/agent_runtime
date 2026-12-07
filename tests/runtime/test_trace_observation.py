"""Independent native-event expectations and persisted v2 lifecycle regressions."""
import base64
from copy import deepcopy
import json
import sys

import pytest

from agent_runtime import extract_tool_trace, inspect_test_run_record, run_task
from agent_runtime.definitions import digest, json_bytes
from agent_runtime.trace_observation import build_tool_trace, SCHEMA
from test_runtime import task, FakeCLI


def record(provider, events, *, stderr=b"", raw=None):
    stdout = b"\n".join(json_bytes(e) for e in events) if raw is None else raw
    return {"transport": provider, "execution_log": {"attempts": [{"attempt_id": "attempt_a", "provider_log": {
        "transport": provider, "byte_capture_exact": True, "output_streams_closed": True,
        "raw_streams": {key: {"encoding": "base64", "data": base64.b64encode(value).decode()}
                        for key, value in (("stdout", stdout), ("stderr", stderr))}}}]}}


def use(call="c", session="s", arguments=None, **extra):
    return {"type": "assistant", "session_id": session, "message": {"content": [
        {"type": "tool_use", "id": call, "name": "mcp__catalog__lookup", "input": arguments, **extra}]}}


def returned(call="c", session="s", error=False):
    return {"type": "user", "session_id": session, "message": {"content": [
        {"type": "tool_result", "tool_use_id": call, "is_error": error, "content": "quota text in ordinary result"}]}}


def codex_item(kind, session=None, **item):
    return {"type": kind, **({"thread_id": session} if session is not None else {}), "item": {
        "id": "c", "type": "mcp_tool_call", "server": "catalog", "tool": "lookup", "arguments": {"symbol": "XYZ"}, **item}}


def test_claude_request_init_model_usage_and_diagnostics_are_distinct_facts():
    events = [
        {"type": "system", "subtype": "init", "session_id": "s", "model": "native-model", "tools": [],
         "mcp_servers": [{"name": "catalog", "status": "connected"}], "skills": [], "plugins": [{"name": "plugin"}]},
        use(arguments={"symbol": "XYZ", "empty": {}, "count": 1}), returned(),
        {"type": "assistant", "session_id": "s", "message": {"model": "native-model", "content": [{"type": "text", "text": "quota/429 business content"}]}},
        {"type": "rate_limit_event", "session_id": "s", "rate_limit_info": {"status": "allowed", "resetsAt": 123}},
        {"type": "result", "session_id": "s", "subtype": "success", "is_error": False, "result": "quota/429 business content",
         "usage": {"input_tokens": 1}, "modelUsage": {"native-model": {"inputTokens": 1, "outputTokens": 2}}},
    ]
    original = record("claude_cli", events)
    before = json_bytes(original)
    trace = build_tool_trace(original)
    call = trace["calls"][0]
    assert trace["schema_version"] == SCHEMA and not trace["interpretation_incomplete"]
    assert call["request"] == {"state": "available", "value": {"symbol": "XYZ", "empty": {}, "count": 1}, "redactions": [], "reason": None}
    assert (call["attempt_index"], call["attempt_id"], call["session_id"], call["call_id"]) == (0, "attempt_a", "s", "c")
    assert (call["tool_name"], call["mcp_server"], call["mcp_tool"], call["status"]) == ("mcp__catalog__lookup", "catalog", "lookup", "returned")
    assert call["sources"] == [{"stream": "stdout", "line": 2, "pointer": "/message/content/0"},
                               {"stream": "stdout", "line": 3, "pointer": "/message/content/0"}]
    attempt = trace["attempts"][0]
    assert attempt["initializations"][0]["skills"] == [] and attempt["initializations"][0]["plugins"] == [{"name": "plugin"}]
    assert attempt["usage_events"][0]["model_usage"] == events[-1]["modelUsage"]
    assert len(attempt["model_observations"]) == 2
    assert [(d["kind"], d["reset_at"]) for d in trace["diagnostics"]] == [("rate_limit_event", 123)]
    assert json_bytes(original) == before and "tool_trace" not in original


def test_failed_claude_result_retains_usage_and_error_before_output_parsing():
    trace = build_tool_trace(record("claude_cli", [
        {"type": "system", "subtype": "init", "model": "native", "session_id": "s"},
        {"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": "s",
         "errors": ["credit balance is too low"], "api_error_status": 429,
         "usage": {"output_tokens": 3}, "modelUsage": {"native": {"outputTokens": 3}}}],
        stderr=b"native diagnostic: rate limit exceeded"))
    attempt = trace["attempts"][0]
    assert attempt["initializations"][0]["skills"] is None  # Absent is not an empty loaded set.
    assert attempt["usage_events"][0]["usage"] == {"output_tokens": 3}
    assert any(d["message"] == "credit balance is too low" and d["http_status"] == 429 for d in trace["diagnostics"])
    assert trace["diagnostics"][-1]["source"] == {"stream": "stderr", "line": 1, "pointer": None}
    assert trace["diagnostics"][-1]["session_id"] is None


def test_codex_thread_identity_and_attempt_boundaries_never_join():
    events = [{"type": "thread.started", "thread_id": "one"}, codex_item("item.started"),
        {"type": "thread.started", "thread_id": "two"}, codex_item("item.started"),
        codex_item("item.completed", session="one", status="completed"), codex_item("item.completed", status="failed", error={"message": "unavailable"}),
        {"type": "turn.completed", "usage": {"input_tokens": 4}}]
    original = record("codex_cli", events)
    original["execution_log"]["attempts"].append(deepcopy(original["execution_log"]["attempts"][0]))
    trace = build_tool_trace(original)
    assert [(c["attempt_index"], c["session_id"], c["status"]) for c in trace["calls"]] == [
        (0, "one", "completed"), (0, "two", "failed"), (1, "one", "completed"), (1, "two", "failed")]
    assert all(c["mcp_server"] == "catalog" and c["mcp_tool"] == "lookup" for c in trace["calls"])
    assert all(a["initializations"] == [] and a["model_observations"] == [] and a["usage_events"][0]["model_usage"] is None for a in trace["attempts"])


def test_duplicate_identity_with_distinct_redacted_values_is_a_conflict():
    trace = build_tool_trace(record("claude_cli", [use(arguments={"api_key": "one"}), use(arguments={"api_key": "two"}), returned()]))
    assert len(trace["calls"]) == 3 and all(c["association"] == "conflict" for c in trace["calls"])
    assert trace["calls"][0]["request"]["redactions"] != trace["calls"][1]["request"]["redactions"]
    assert trace["interpretation_incomplete"] and any(d["kind"] == "call_identity_conflict" for d in trace["diagnostics"])


@pytest.mark.parametrize("arguments,state", [({}, "available"), (None, "available"), ("opaque", "withheld")])
def test_request_value_states(arguments, state):
    trace = build_tool_trace(record("claude_cli", [use(arguments=arguments), returned()]))
    assert trace["calls"][0]["request"]["state"] == state
    if state == "available":
        assert trace["calls"][0]["request"]["value"] == arguments


def test_unreported_request_and_unscoped_calls_do_not_become_empty_or_identified():
    event = use(); del event["message"]["content"][0]["input"]
    trace = build_tool_trace(record("claude_cli", [event, returned()]))
    assert trace["calls"][0]["request"]["state"] == "unreported" and trace["interpretation_incomplete"]
    unscoped = build_tool_trace(record("codex_cli", [codex_item("item.started"), codex_item("item.completed", status="completed")]))
    assert len(unscoped["calls"]) == 2 and all(c["association"] == "unidentified" for c in unscoped["calls"])


def test_scoped_redaction_preserves_ordinary_short_values_and_reports_paths():
    value = {"count": "1", "nested": {"api_key": "SECRET"}, "url": "https://:URLSECRET@host/mcp",
             "command": "curl --token ARGSECRET https://host?access_token=QUERYSECRET", "reference": "${ENV_NAME}"}
    trace = build_tool_trace(record("claude_cli", [use(arguments=value), returned()], stderr=b"Authorization: Bearer HEADERSECRET\nquota exhausted"))
    request = trace["calls"][0]["request"]
    assert request["state"] == "redacted" and request["value"]["count"] == "1" and request["value"]["reference"] == "${ENV_NAME}"
    assert {"path": "/nested/api_key", "sha256": digest(json_bytes("SECRET"))} in request["redactions"]
    encoded = json_bytes(trace).decode()
    assert all(secret not in encoded for secret in ["SECRET", "URLSECRET", "ARGSECRET", "QUERYSECRET", "HEADERSECRET"])
    assert trace["diagnostics"][-1]["message"] == "quota exhausted"


def test_invalid_utf8_budgets_and_capture_completeness_are_independent():
    original = record("codex_cli", [{"type": "thread.started", "thread_id": "s"}, codex_item("item.completed", status="completed")], stderr=b"\xff\nrate limit")
    trace = build_tool_trace(original)
    assert trace["attempts"][0]["capture"]["byte_capture_exact"] is True
    assert trace["interpretation_incomplete"] and any(d["kind"] == "invalid_stderr_encoding" for d in trace["diagnostics"])
    assert trace["diagnostics"][-1]["message"] == "rate limit"
    assert build_tool_trace(original, max_events=1)["truncated"]
    assert build_tool_trace(original, max_bytes=1)["truncated"]
    original["execution_log"]["attempts"][0]["provider_log"]["output_streams_closed"] = False
    assert build_tool_trace(original)["interpretation_incomplete"]


def test_saved_snapshot_is_authoritative_and_reading_cannot_backfill_or_mutate():
    original = record("claude_cli", [use(arguments={}), returned()])
    saved = build_tool_trace(original)
    assert extract_tool_trace(original)["schema_version"] == "runtime_tool_trace_v1"
    original["tool_trace"] = saved
    original["execution_log"] = {}  # Stored facts do not depend on reinterpreting mutable raw input.
    assert extract_tool_trace(original) == saved
    extracted = extract_tool_trace(original); extracted["calls"].clear()
    assert saved["calls"]
    for bad in (None, {}, {"schema_version": "future"}):
        with pytest.raises(ValueError, match="tool_trace"):
            extract_tool_trace({**original, "tool_trace": bad})
    with pytest.raises(ValueError, match="read limits"):
        extract_tool_trace(original, max_bytes=1)


@pytest.mark.parametrize("exit_code", [0, 1])
def test_runtime_saves_v2_on_success_and_failure_and_replays_without_regeneration(tmp_path, task, monkeypatch, exit_code):
    from agent_runtime import trace_observation
    record_value = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI(returncode=exit_code), request_id="once")
    assert record_value["status"] == ("completed" if exit_code == 0 else "failed")
    assert record_value["tool_trace"]["schema_version"] == SCHEMA
    assert inspect_test_run_record(record_value["record_path"], view="tools")["tools"] == record_value["tool_trace"]
    monkeypatch.setattr(trace_observation, "build_tool_trace", lambda *a, **k: pytest.fail("replay reinterpreted raw data"))
    assert run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI(), request_id="once") == record_value


def test_projection_failure_never_replaces_actual_execution_status(tmp_path, task, monkeypatch):
    from agent_runtime import trace_observation
    def broken(*args):
        raise RuntimeError("PRIVATE-ERROR")
    monkeypatch.setattr(trace_observation._Projection, "project", broken)
    value = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    assert value["status"] == "completed" and value["failure_detail"] is None
    assert value["tool_trace"]["interpretation_incomplete"] and "PRIVATE-ERROR" not in json_bytes(value["tool_trace"]).decode()


def test_malformed_known_fields_and_unknown_events_are_not_silent_success():
    trace = build_tool_trace(record("claude_cli", [
        {"type": "error", "error": "insufficient_quota"},
        {"type": "result", "is_error": True, "subtype": "error", "errors": "rate limit"},
        {"type": "system", "subtype": "new_tool_protocol"}]))
    assert trace["interpretation_incomplete"]
    assert any(d["message"] == "insufficient_quota" for d in trace["diagnostics"])
    assert sum(d["message"] == "rate limit" for d in trace["diagnostics"]) == 1
    assert any(d["kind"] == "unknown_event" for d in trace["diagnostics"])


def test_unencodable_request_retains_call_identity_and_unreadable_state():
    event = json.dumps(use(arguments={"value": "\ud800"})).encode()
    trace = build_tool_trace(record("claude_cli", [], raw=event))
    assert trace["calls"][0]["call_id"] == "c"
    assert trace["calls"][0]["request"]["state"] == "unreadable"
    assert trace["interpretation_incomplete"]


def test_incomplete_saved_v2_call_never_falls_back_to_raw():
    original = record("claude_cli", [use(arguments={}), returned()])
    original["tool_trace"] = build_tool_trace(original)
    del original["tool_trace"]["calls"][0]["request"]
    with pytest.raises(ValueError, match="invalid call"):
        extract_tool_trace(original)


def test_cancelled_run_keeps_v2_and_independent_stop_facts(tmp_path, task):
    value = run_task(tmp_path, task, {}, cli_path=sys.executable, process_runner=FakeCLI(stop=KeyboardInterrupt()))
    assert value["status"] == "cancelled" and value["process"]["stop_confirmed"] is False
    assert value["tool_trace"]["schema_version"] == SCHEMA and value["tool_trace"]["interpretation_incomplete"]


def test_agy_known_calls_keep_parameters_and_actual_completion():
    step = {"conversation_id": "agy-session", "step_index": 1, "step_type": "tool", "tool_name": "read_file",
            "tool_info": {"parameters": {"path": "a.txt"}}}
    trace = build_tool_trace(record("antigravity_cli", [{"event": "step_update", "step_update": {**step, "state": "RUNNING"}},
        {"event": "step_update", "step_update": {**step, "state": "DONE", "duration_seconds": 0.5}}]))
    assert len(trace["calls"]) == 1 and trace["calls"][0]["request"]["value"] == {"path": "a.txt"}
    assert trace["calls"][0]["status"] == "completed" and trace["calls"][0]["duration_seconds"] == 0.5


def test_plain_stdout_failure_is_preserved_with_explicit_interpretation_warning():
    trace = build_tool_trace(record("codex_cli", [], raw=b'quota exhausted, {"api_key":"SENSITIVE"}\n'))
    assert trace["interpretation_incomplete"] and trace["diagnostics"][0]["kind"] == "invalid_stdout_event"
    assert "quota exhausted" in trace["diagnostics"][0]["message"]
    assert "SENSITIVE" not in json_bytes(trace).decode() and trace["diagnostics"][0]["message_state"] == "redacted"


def test_utf16_is_not_silently_accepted_as_native_utf8_jsonl():
    trace = build_tool_trace(record("codex_cli", [], raw=json.dumps({"type": "thread.started", "thread_id": "s"}).encode("utf-16")))
    assert trace["interpretation_incomplete"] and any(d["kind"] == "invalid_stdout_encoding" for d in trace["diagnostics"])


def test_empty_captured_streams_are_not_complete_interpretation():
    trace = build_tool_trace(record("claude_cli", []))
    assert trace["attempts"][0]["capture"]["stdout"] == {"origin": "raw_bytes", "byte_count": 0, "inspected_bytes": 0}
    assert trace["attempts"][0]["capture"]["output_streams_closed"] is True and trace["interpretation_incomplete"]


def test_native_fixture_failure_persists_usage_and_stderr_without_success_parsing(tmp_path, task, monkeypatch):
    import test_setup_cli as fixture
    events = [{"type": "system", "subtype": "init", "session_id": "failure", "model": "native-fixture"},
        {"type": "result", "session_id": "failure", "subtype": "error_during_execution", "is_error": True,
         "errors": ["insufficient_quota"], "api_error_status": 429, "usage": {"output_tokens": 2},
         "modelUsage": {"native-fixture": {"outputTokens": 2}}}]
    body = b"\n".join(json_bytes(event) for event in events)
    script = ("import sys\nif '--version' in sys.argv: print('synthetic-native-cli'); sys.exit(0)\n"
              "sys.stdin.buffer.read()\n"
              f"sys.stdout.buffer.write({body!r}); sys.stdout.flush()\n"
              "sys.stderr.write('rate limit from native fixture\\n'); sys.exit(1)\n")
    monkeypatch.setattr(fixture, "_FAKE_CLI", script)
    program = fixture._fake_cli(tmp_path / "bin", "fixture", {})
    value = run_task(tmp_path / "host", task, {}, cli_path=program, model="native-fixture", effort="low", timeout=20)
    assert value["status"] == "failed" and value["process"]["stop_confirmed"] is True
    trace = value["tool_trace"]
    assert trace["attempts"][0]["usage_events"][0]["model_usage"] == {"native-fixture": {"outputTokens": 2}}
    assert any(row["message"] == "insufficient_quota" and row["http_status"] == 429 for row in trace["diagnostics"])
    assert any(row["kind"] == "stderr" and row["message"] == "rate limit from native fixture" for row in trace["diagnostics"])


def test_discarded_partial_line_still_consumes_the_shared_byte_budget():
    trace = build_tool_trace(record("codex_cli", [], raw=b"x" * 100, stderr=b"quota\n"), max_bytes=10)
    assert trace["bytes_read"] == 10
    assert trace["attempts"][0]["capture"]["stdout"]["inspected_bytes"] == 10
    assert trace["attempts"][0]["capture"]["stderr"]["inspected_bytes"] == 0
    assert not trace["diagnostics"] and trace["truncated"] and trace["interpretation_incomplete"]
