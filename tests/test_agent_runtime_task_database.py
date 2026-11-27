"""Task database access for native project Agents: config binding, startup descriptor, SQL entry.

Substitutes are named where used: a stdlib stand-in for the Claude/Codex program (started by
Runtime's own process runner, as in test_agent_runtime_invocation_assembly), a DB-API stand-in
connection for transaction order, and a credential-client double. The real_run test at the end
uses PostgreSQL through AGENT_RUNTIME_TEST_DATABASE_URL and the real psycopg connection path.
"""
from __future__ import annotations

import base64
import datetime
import decimal
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

import pytest

import agent_runtime
from agent_runtime import load_runtime_config, run_local_workflow_test
from agent_runtime.invocation import invocation_claude_cli_execution as claude
from agent_runtime.invocation import invocation_codex_module_invocation as codex
from agent_runtime.invocation.invocation_local_resource_preparation import (
    INVOCATION_LOCATIONS_HEADING, TASK_DATABASE_HEADING, compose_invocation_prompt,
)
from agent_runtime.testing import conformance_pattern_examples as examples
from agent_runtime.testing import conformance_task_database_access as task_db
from agent_runtime.testing import conformance_test_run_archiving as archiving
from agent_runtime.testing.conformance_task_database_access import run_task_database_sql
from test_agent_runtime_claude_native_tools import SYNTHETIC_CLAUDE_HELP, _scripted_cli

# Read at import, like the other real_run PostgreSQL tests.
_TEST_DATABASE_URL = os.environ.get("AGENT_RUNTIME_TEST_DATABASE_URL")
# Distinct values, so a leak of any binding field into a prompt, trace or output is visible.
_BINDING = {"host": "task-db-host.invalid", "port": 5439, "database": "task_workspace",
            "user": "task_role_probe", "schema": "task_probe_data",
            "password_credential": "project001.postgresql.task_role_probe"}
_PRIVATE = ("task-db-host.invalid", "5439", "task_role_probe", "project001.postgresql.task_role_probe")
_PACKAGED_SKILL = Path(agent_runtime.__file__).parent / "skills" / "agent-runtime-task-data" / "SKILL.md"


def _config(root: Path, **document) -> Path:
    path = Path(root) / ".runtime" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    current = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    path.write_text(json.dumps({**current, **document}), encoding="utf-8")
    return path


# --- Config binding and descriptor --------------------------------------------------------------

@pytest.mark.deterministic
def test_without_a_binding_the_config_result_and_routes_are_unchanged(tmp_path):
    archive = {**_BINDING, "schema": "runtime_archive"}
    _config(tmp_path, run_archive=archive)
    config = load_runtime_config(tmp_path)
    assert "task_database" not in config and config["run_archive"] == archive
    assert task_db.task_database_descriptor(tmp_path) is None
    # Never a fallback to another database binding.
    with pytest.raises(ValueError, match="no task_database binding"):
        run_task_database_sql(tmp_path, "SELECT 1", connection_factory=lambda: pytest.fail("connected"))


@pytest.mark.deterministic
@pytest.mark.parametrize("change", [{"port": "5432"}, {"schema": "Task-Data"}, {"password_credential": "Bad Name"},
                                    {"password": "x"}, {"database_url_env": "DSN"}, {"host": ""}])
def test_binding_has_exactly_the_central_fields(tmp_path, change):
    entry = {key: value for key, value in {**_BINDING, **change}.items()}
    _config(tmp_path, task_database=entry)
    with pytest.raises(ValueError, match="task_database"):
        load_runtime_config(tmp_path)
    _config(tmp_path, task_database=_BINDING)
    assert load_runtime_config(tmp_path)["task_database"] == _BINDING


@pytest.mark.deterministic
def test_descriptor_names_the_exact_entry_schema_and_packaged_skill_only(tmp_path):
    _config(tmp_path, task_database=_BINDING)
    descriptor = task_db.task_database_descriptor(tmp_path)
    assert descriptor == {
        "command": [str(Path(sys.executable).absolute()), "-m",
                    "agent_runtime.testing.conformance_task_database_access", "--root", str(tmp_path.resolve())],
        "database": "task_workspace", "schema": "task_probe_data", "skill": str(_PACKAGED_SKILL.resolve())}
    text = json.dumps(descriptor)
    assert not any(value in text for value in _PRIVATE)
    skill = Path(descriptor["skill"]).read_text(encoding="utf-8")
    assert skill.startswith("---\nname: agent-runtime-task-data\n") and "Runtime Task Database" in skill


# --- Prompt segment and Adapter admission --------------------------------------------------------

_LOCATIONS = {"working_directory": "C:/project", "temporary_directory_variables": ["TMPDIR", "TEMP", "TMP"]}
_ENVELOPE = "## Task\n\nDo the task.\n\nReturn only JSON."


@pytest.mark.deterministic
def test_prompt_segment_sits_between_locations_and_the_unchanged_envelope(tmp_path):
    _config(tmp_path, task_database=_BINDING)
    descriptor = task_db.task_database_descriptor(tmp_path)
    plain = compose_invocation_prompt(_LOCATIONS, _ENVELOPE)
    assert plain == compose_invocation_prompt(_LOCATIONS, _ENVELOPE, task_database=None)
    assert TASK_DATABASE_HEADING not in plain and compose_invocation_prompt(None, _ENVELOPE) == _ENVELOPE
    composed = compose_invocation_prompt(_LOCATIONS, _ENVELOPE, task_database=descriptor)
    locations_part = plain[:-len(_ENVELOPE)]
    assert composed.startswith(locations_part + TASK_DATABASE_HEADING + "\n\n")
    assert composed.endswith("\n\n" + _ENVELOPE) and composed.count(_ENVELOPE) == 1
    section = composed[len(locations_part):-len(_ENVELOPE)]
    start = section.index("{")
    assert json.loads(section[start:]) == descriptor
    with pytest.raises(ValueError, match="invocation locations"):
        compose_invocation_prompt(None, _ENVELOPE, task_database=descriptor)
    with pytest.raises(ValueError, match="exactly command, database, schema and skill"):
        compose_invocation_prompt(_LOCATIONS, _ENVELOPE, task_database={**descriptor, "host": "x"})


@pytest.mark.deterministic
def test_adapters_take_the_descriptor_only_for_native_project(tmp_path):
    _config(tmp_path, task_database=_BINDING)
    descriptor = task_db.task_database_descriptor(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    cli = tmp_path / "claude.exe"
    cli.write_bytes(b"")
    common = dict(release_registry=None, workspace_root=tmp_path / "attempts", project_directory=project)
    with pytest.raises(ValueError, match="only to a native_project call"):
        claude.ClaudeAdapter(artifact_host=None, cli_path=cli, task_database=descriptor, **common)
    with pytest.raises(ValueError, match="exactly command"):
        claude.ClaudeAdapter(artifact_host=None, cli_path=cli, native_project=True,
                             task_database={**descriptor, "password_credential": "x"}, **common)
    claude.ClaudeAdapter(artifact_host=None, cli_path=cli, native_project=True, task_database=descriptor, **common)

    class Host:
        def read_bytes(self, ref): ...
        def commit_failure_detail(self, *args, **kwargs): ...
        def commit_attempt_trace(self, *args, **kwargs): ...
    workspace = dict(common, workspace_root=(tmp_path / "attempts").resolve())
    for mode in ("configured", "host"):
        with pytest.raises(ValueError, match="only to a native_project call"):
            codex.CodexCliAgentWorkspaceModuleExecutor(artifact_host=Host(), codex_execution_mode=mode,
                                                       task_database=descriptor, **workspace)
    codex.CodexCliAgentWorkspaceModuleExecutor(artifact_host=Host(), codex_execution_mode="host", native_project=True,
                                               task_database=descriptor, **workspace)


# --- What each CLI actually receives -------------------------------------------------------------

# A Provider substitute for both CLIs: answers the preflight probes, saves stdin and, when the
# Task Database section is present, runs the exact command from it as a real child of the CLI's
# environment, with a credential location that holds no client.
_STAND_IN = r'''
import json, os, subprocess, sys
config = json.load(open(CONFIG, encoding="utf-8"))
args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.999 (stand-in)"); sys.exit(0)
if args == ["--help"]:
    print(HELP); sys.exit(0)
if args[-3:] == ["mcp", "list", "--json"]:
    print("[]"); sys.exit(0)
stdin = sys.stdin.buffer.read()
with open(config["capture"], "wb") as stream:
    stream.write(stdin)
text = stdin.decode("utf-8")
facts = {}
if HEADING in text:
    start = text.index("{", text.index(HEADING))
    descriptor = json.loads(text[start:text.index("\n}\n", start) + 2])
    sql = os.path.join(os.environ["TMPDIR"], "probe.sql")
    with open(sql, "w", encoding="utf-8") as stream:
        stream.write("SELECT 1")
    environment = dict(os.environ, PYTHONPATH=config["source"], LOCALAPPDATA=config["local_app_data"])
    child = subprocess.run(descriptor["command"] + ["--sql-file", sql], capture_output=True, text=True,
                           timeout=120, env=environment, stdin=subprocess.DEVNULL)
    facts["task_database"] = [child.returncode, child.stdout, child.stderr]
with open(config["facts"], "w", encoding="utf-8") as stream:
    json.dump(facts, stream)
output = config["output"]
if "exec" in args:
    events = [{"type": "thread.started", "thread_id": "stand-in"}, {"type": "turn.started"},
              {"type": "item.completed", "item": {"type": "agent_message", "id": "answer", "text": json.dumps(output)}},
              {"type": "turn.completed", "usage": {"input_tokens": 8, "output_tokens": 3}}]
else:
    model = args[args.index("--model") + 1]
    events = [{"type": "system", "subtype": "init", "model": model, "permissionMode": "dontAsk", "tools": [],
               "skills": [], "plugins": [], "slash_commands": [], "mcp_servers": []},
              {"type": "result", "subtype": "success", "is_error": False, "structured_output": output,
               "modelUsage": {model: {"canonicalModel": model.removesuffix("[1m]"), "outputTokens": 3}},
               "usage": {"input_tokens": 7, "output_tokens": 3, "cache_read_input_tokens": 0,
                         "cache_creation_input_tokens": 0}}]
for event in events:
    print(json.dumps(event))
'''
_OUTPUTS = {"code_change": {"changed_files": ["pricing.py"], "check_command": "stand-in", "passed": True}}


@pytest.fixture
def short_root():
    """Windows keeps 260-character paths here; pytest's tmp_path is too deep for nested Attempt folders."""
    root = Path(tempfile.gettempdir()) / f"ar tdb {uuid.uuid4().hex[:6]}"
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _run(tmp_path, short_root, monkeypatch, pattern, transport, *, native):
    manifest = examples.prepare_pattern_example(short_root / "runs", pattern, transport)
    host = Path(manifest["host_root"])
    _config(host, task_database=_BINDING)
    if pattern == "structured_output":
        output = {"order_id": manifest["expected"]["order_id"], "urgent": manifest["expected"]["urgent"],
                  "total_quantity": manifest["expected"]["total_quantity"],
                  "lines": [{"sku": sku, "quantity": quantity}
                            for sku, quantity in manifest["expected"]["lines"].items()]}
    else:
        output = _OUTPUTS[pattern]
    (tmp_path / "local_app_data").mkdir(exist_ok=True)
    config = {"capture": str(tmp_path / "stdin.bin"), "facts": str(tmp_path / "facts.json"), "output": output,
              "source": str(Path(agent_runtime.__file__).parents[1]),
              "local_app_data": str(tmp_path / "local_app_data")}
    (tmp_path / "stand_in.json").write_text(json.dumps(config), encoding="utf-8")
    header = (f"CONFIG = {str(tmp_path / 'stand_in.json')!r}\nHELP = {SYNTHETIC_CLAUDE_HELP!r}\n"
              f"HEADING = {TASK_DATABASE_HEADING!r}\n")
    program = _scripted_cli(tmp_path / "bin" / transport.removesuffix("_cli"), header + _STAND_IN, monkeypatch)
    options = {} if transport == "claude_cli" else {"model_id": "gpt-5.5", "reasoning_profile": "high"}
    if native:
        options.update(native_project=True, read_only_dependencies=(),
                       **({"codex_execution_mode": "host"} if transport == "codex_cli" else {}))
    else:
        options["command_permits"] = tuple(manifest["command_permits"])
    record = run_local_workflow_test(
        host, selection=Path(manifest["selection_path"]),
        input_payload=json.loads(Path(manifest["input_path"]).read_text(encoding="utf-8")),
        transport_kind=transport, cli_path=program,
        project_directory=None if manifest["project_directory"] is None else Path(manifest["project_directory"]),
        **options)
    assert record["status"] == "completed", (record.get("failure_detail"),
                                             record.get("provider_trace", {}).get("adapter_failure"))
    stdin = (tmp_path / "stdin.bin").read_bytes().decode("utf-8")
    facts = json.loads((tmp_path / "facts.json").read_text(encoding="utf-8"))
    return host, record, stdin, facts


@pytest.mark.fake_run
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_native_project_agent_receives_the_descriptor_and_its_command_runs(tmp_path, short_root, monkeypatch,
                                                                           transport):
    host, record, stdin, facts = _run(tmp_path, short_root, monkeypatch, "code_change", transport, native=True)
    descriptor = task_db.task_database_descriptor(host)
    trace = record["provider_trace"]
    configuration = trace["effective_configuration"]
    # The bytes the CLI read are the recorded actual_prompt, rebuilt exactly from the recorded values.
    assert stdin == trace["actual_prompt"] == record["execution_log"]["attempts"][0]["provider_log"]["actual_prompt"]
    assert configuration["native_project"] is True and configuration["task_database"] == descriptor
    locations = configuration["invocation_locations"]
    assert "task_database" not in locations
    envelope = stdin[len(compose_invocation_prompt(locations, "", task_database=descriptor)):]
    assert stdin == compose_invocation_prompt(locations, envelope, task_database=descriptor)
    assert stdin.startswith(INVOCATION_LOCATIONS_HEADING) and TASK_DATABASE_HEADING not in envelope
    assert not any(value in stdin for value in _PRIVATE) and not any(value in json.dumps(trace) for value in _PRIVATE)
    # A real child in the CLI's environment ran the exact command: it read this root's binding and
    # stopped at the credential client (absent here), reporting only its code.
    status, out, err = facts["task_database"]
    assert (status, out) == (1, "")
    assert json.loads(err) == {"error_type": "TaskDatabaseCredentialError", "error_code": "CLIENT_NOT_INSTALLED",
                               "sqlstate": None, "message": "central credential client failed: CLIENT_NOT_INSTALLED",
                               "detail": None, "hint": None, "committed": False}


@pytest.mark.fake_run
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
@pytest.mark.parametrize("pattern", ["structured_output", "code_change"])
def test_other_routes_receive_nothing_with_a_configured_binding(tmp_path, short_root, monkeypatch, transport, pattern):
    _, record, stdin, facts = _run(tmp_path, short_root, monkeypatch, pattern, transport, native=False)
    assert TASK_DATABASE_HEADING not in stdin and "task_database" not in facts
    assert "task_database" not in record["provider_trace"]["effective_configuration"]
    locations = record["provider_trace"]["effective_configuration"].get("invocation_locations")
    if locations is None:
        assert pattern == "structured_output"
    else:
        assert stdin == compose_invocation_prompt(locations, stdin[len(compose_invocation_prompt(locations, "")):])


# --- The SQL entry ------------------------------------------------------------------------------

class _Column:
    def __init__(self, name):
        self.name = name


class _Cursor:
    """DB-API stand-in: each statement in the script yields one prepared result set."""

    def __init__(self, connection):
        self.connection, self.results, self.description = connection, [], None

    def execute(self, sql, params=None):
        self.connection.executed.append((sql, params))
        if "fail" in sql:
            raise RuntimeError("statement failed")
        self.results = list(self.connection.results)
        self._load()

    def _load(self):
        columns, rows, status = self.results.pop(0)
        self.description = None if columns is None else [_Column(name) for name in columns]
        self.rows, self.statusmessage = rows, status
        self.rowcount = len(rows) if rows is not None else 1

    def fetchall(self):
        return self.rows

    def nextset(self):
        if not self.results:
            return None
        self._load()
        return True

    def close(self):
        self.connection.events.append("cursor_close")


class _Connection:
    def __init__(self, results):
        self.results, self.executed, self.events = results, [], []

    def cursor(self):
        return _Cursor(self)

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")

    def close(self):
        self.events.append("close")


@pytest.mark.fake_run
def test_results_commit_and_values_are_json(tmp_path):
    _config(tmp_path, task_database=_BINDING)
    connection = _Connection([
        (None, None, "CREATE TABLE"),
        (["symbol", "close", "day", "raw", "blob", "ratio"],
         [["ABC", decimal.Decimal("101.250000"), datetime.date(2026, 11, 26), {"k": [decimal.Decimal("1.5")]},
           b"\x00\xff", float("nan")]], "SELECT 1"),
    ])
    result = run_task_database_sql(tmp_path, "CREATE TABLE t (); SELECT ...", connection_factory=lambda: connection)
    assert connection.events == ["cursor_close", "commit", "close"]
    assert result == {"schema_version": "runtime_task_database_result_v1", "database": "task_workspace",
                      "schema": "task_probe_data", "committed": True, "results": [
                          {"status": "CREATE TABLE", "rowcount": 1, "columns": None, "rows": None},
                          {"status": "SELECT 1", "rowcount": 1,
                           "columns": ["symbol", "close", "day", "raw", "blob", "ratio"],
                           "rows": [["ABC", "101.250000", "2026-11-26", {"k": ["1.5"]},
                                     {"base64": base64.b64encode(b"\x00\xff").decode()}, "nan"]]}]}
    json.dumps(result, allow_nan=False)


@pytest.mark.fake_run
def test_a_failed_statement_rolls_back_and_params_bind_natively(tmp_path):
    from psycopg.types.json import Jsonb
    _config(tmp_path, task_database=_BINDING)
    failing = _Connection([])
    with pytest.raises(RuntimeError, match="statement failed"):
        run_task_database_sql(tmp_path, "INSERT ... fail", connection_factory=lambda: failing)
    assert failing.events == ["cursor_close", "rollback", "close"]
    connection = _Connection([(None, None, "INSERT 0 2")])
    params = {"rows": [{"symbol": "A", "close": 1.5}], "meta": {"source": "mcp"}, "symbols": ["A", "B"], "n": 2}
    run_task_database_sql(tmp_path, "INSERT ... %(rows)s", params=params, connection_factory=lambda: connection)
    (sql, bound), = connection.executed
    assert type(bound["rows"]) is Jsonb and bound["rows"].obj == params["rows"]
    assert type(bound["meta"]) is Jsonb and bound["symbols"] == ["A", "B"] and bound["n"] == 2
    for invalid in ("text", 3):
        with pytest.raises(ValueError, match="params must be"):
            run_task_database_sql(tmp_path, "SELECT %s", params=invalid, connection_factory=lambda: connection)


@pytest.mark.fake_run
def test_cli_reads_the_password_privately_and_reports_credential_failures_by_code(tmp_path, monkeypatch, capsys):
    _config(tmp_path, task_database=_BINDING)
    client = tmp_path / "local_app_data" / Path(*archiving._CREDENTIAL_CLIENT)
    client.parent.mkdir(parents=True)
    client.write_bytes(b"")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local_app_data"))
    secret = "sentinel-" + uuid.uuid4().hex
    reply = {"value": subprocess.CompletedProcess([], 0, json.dumps(secret), "")}
    calls, connections = [], []
    monkeypatch.setattr(archiving.subprocess, "run", lambda argv, **kwargs: calls.append(argv) or reply["value"])

    class Psycopg:
        Error = Exception

        @staticmethod
        def connect(**kwargs):
            connections.append(kwargs)
            return _Connection([(["one"], [[1]], "SELECT 1")])
    monkeypatch.setattr(task_db, "_psycopg", lambda: Psycopg)
    sql = tmp_path / "query.sql"
    sql.write_bytes("\ufeffSELECT 1".encode("utf-8"))  # A BOM, as PowerShell may write.
    assert task_db.main(["--root", str(tmp_path), "--sql-file", str(sql)]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["results"][0]["rows"] == [[1]]
    assert calls == [[str(client), "get", _BINDING["password_credential"]]]
    assert connections == [{"host": _BINDING["host"], "port": _BINDING["port"], "dbname": _BINDING["database"],
                            "user": _BINDING["user"], "password": secret, "connect_timeout": 8,
                            "options": "-c client_encoding=UTF8 -c timezone=UTC -c search_path=task_probe_data"}]
    assert secret not in captured.out + captured.err
    reply["value"] = subprocess.CompletedProcess([], 1, "", "LOGIN_REQUIRED: sign in")
    assert task_db.main(["--root", str(tmp_path), "--sql-file", str(sql)]) == 1
    failure = json.loads(capsys.readouterr().err)
    assert (failure["error_type"], failure["error_code"], failure["committed"]) == (
        "TaskDatabaseCredentialError", "LOGIN_REQUIRED", False)
    assert len(connections) == 1


# --- Real PostgreSQL ----------------------------------------------------------------------------

@pytest.mark.real_run
@pytest.mark.skipif(not _TEST_DATABASE_URL, reason="requires AGENT_RUNTIME_TEST_DATABASE_URL")
def test_postgres_write_readback_rollback_and_json_values(tmp_path, monkeypatch, capsys):
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    parts = conninfo_to_dict(_TEST_DATABASE_URL)
    schema = f"task_data_test_{uuid.uuid4().hex[:16]}"
    _config(tmp_path, task_database={"host": parts.get("host") or "localhost", "port": int(parts.get("port") or 5432),
                                     "database": parts["dbname"], "user": parts["user"], "schema": schema,
                                     "password_credential": "test.postgresql.task_data"})
    # The real connection path with the test database's own password in place of the credential client.
    monkeypatch.setattr(task_db, "_read_password_credential", lambda name: parts.get("password") or "")

    def cli(sql, params=None):
        sql_path = tmp_path / f"{uuid.uuid4().hex}.sql"
        sql_path.write_text(sql, encoding="utf-8")
        argv = ["--root", str(tmp_path), "--sql-file", str(sql_path)]
        if params is not None:
            params_path = tmp_path / f"{uuid.uuid4().hex}.json"
            params_path.write_text(json.dumps(params), encoding="utf-8")
            argv += ["--params-file", str(params_path)]
        status = task_db.main(argv)
        captured = capsys.readouterr()
        return status, json.loads(captured.out if status == 0 else captured.err)

    try:
        with psycopg.connect(_TEST_DATABASE_URL, autocommit=True) as connection:
            connection.execute(f"CREATE SCHEMA {schema}")
        status, created = cli("CREATE TABLE IF NOT EXISTS prices (symbol text PRIMARY KEY, trade_date date, "
                              "close numeric(18,6), raw jsonb, blob bytea); SELECT count(*) AS n FROM prices")
        assert status == 0 and [row["status"] for row in created["results"]] == ["CREATE TABLE", "SELECT 1"]
        assert created["results"][1]["rows"] == [[0]] and created["schema"] == schema
        rows = [{"symbol": "AAA", "trade_date": "2026-11-26", "close": "101.25", "raw": {"src": "mcp", "v": [1, 2]}},
                {"symbol": "BBB", "trade_date": "2026-11-25", "close": "7.5", "raw": {"src": "mcp", "v": []}}]
        status, inserted = cli(
            "INSERT INTO " + schema + ".prices (symbol, trade_date, close, raw, blob) "
            "SELECT r.symbol, r.trade_date::date, r.close::numeric, r.raw, decode(%(blob)s, 'base64') "
            "FROM jsonb_to_recordset(%(rows)s) AS r(symbol text, trade_date text, close text, raw jsonb)",
            {"rows": rows, "blob": base64.b64encode(b"\x00\x01\xfe").decode()})
        assert status == 0 and inserted["results"] == [
            {"status": "INSERT 0 2", "rowcount": 2, "columns": None, "rows": None}]
        # A file whose second statement fails commits nothing, including its first statement.
        status, failure = cli(f"INSERT INTO prices (symbol) VALUES ('CCC'); INSERT INTO {schema}.missing VALUES (1)")
        assert status == 1 and failure["sqlstate"] == "42P01" and failure["committed"] is False
        assert "missing" in failure["message"]
        status, readback = cli("SELECT symbol, trade_date, close, raw, blob FROM prices WHERE symbol = ANY(%s) "
                               "ORDER BY symbol", [["AAA", "BBB", "CCC"]])
        assert status == 0 and readback["results"][0]["columns"] == ["symbol", "trade_date", "close", "raw", "blob"]
        blob = {"base64": base64.b64encode(b"\x00\x01\xfe").decode()}
        assert readback["results"][0]["rows"] == [
            ["AAA", "2026-11-26", "101.250000", {"src": "mcp", "v": [1, 2]}, blob],
            ["BBB", "2026-11-25", "7.500000", {"src": "mcp", "v": []}, blob]]
        # Independent readback on a new connection of the test database's owner.
        with psycopg.connect(_TEST_DATABASE_URL) as connection:
            assert connection.execute(f"SELECT count(*) FROM {schema}.prices").fetchone()[0] == 2
    finally:
        with psycopg.connect(_TEST_DATABASE_URL, autocommit=True) as connection:
            connection.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


# --- The documented runnable sample -------------------------------------------------------------

_RUNBOOK = Path(__file__).resolve().parents[1] / "docs" / "agent_runtime_registration_runbook.md"
# A Claude stand-in playing the Agent: one MCP call, a write and a readback through the descriptor's
# command, and the structured answer; the "table" is a JSON file the host-readback stand-in reads.
_SAMPLE_AGENT = r'''
import json, sys
config = json.load(open(CONFIG, encoding="utf-8"))
args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.999 (stand-in)"); sys.exit(0)
if args == ["--help"]:
    print(HELP); sys.exit(0)
text = sys.stdin.buffer.read().decode("utf-8")
start = text.index("{", text.index(HEADING))
descriptor = json.loads(text[start:text.index("\n}\n", start) + 2])
command = " ".join(descriptor["command"])
rows = [["2026-11-16", "101.250000"], ["2026-11-17", "102.500000"]]
with open(config["table"], "w", encoding="utf-8") as stream:
    json.dump(rows, stream)
model = args[args.index("--model") + 1]
def use(identity, name, arguments, result):
    return [{"type": "assistant", "message": {"model": model, "content": [
                {"type": "tool_use", "id": identity, "name": name, "input": arguments}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": identity, "is_error": False, "content": result}]}}]
events = [{"type": "system", "subtype": "init", "model": model, "permissionMode": "dontAsk", "tools": [],
           "skills": [], "plugins": [], "slash_commands": [], "mcp_servers": []}]
events += use("m1", "mcp__dymon-mcp__equity__v1_get_pricing", {"security": "AAPL US Equity"}, json.dumps(rows))
events += use("d1", "Bash", {"command": command + " --sql-file write.sql --params-file rows.json"}, "INSERT 0 2")
events += use("d2", "Bash", {"command": command + " --sql-file readback.sql"}, json.dumps(rows))
output = {"mcp_tool": config["mcp_tool"], "rows_written": 2,
          "readback": [{"price_date": day, "close": close} for day, close in config["answer"]]}
events.append({"type": "result", "subtype": "success", "is_error": False, "structured_output": output,
               "modelUsage": {model: {"canonicalModel": model, "outputTokens": 3}},
               "usage": {"input_tokens": 7, "output_tokens": 3, "cache_read_input_tokens": 0,
                         "cache_creation_input_tokens": 0}})
for event in events:
    print(json.dumps(event))
'''


def _documented_sample() -> tuple[str, list[str]]:
    """The Python the runbook pipes to the interpreter, and the PowerShell variables it passes, in order."""
    body = _RUNBOOK.read_text(encoding="utf-8")
    start = body.index('<a id="task-database-example"></a>')
    end = body.index("'@ | & $Python - ", start)
    block = body[start:end]
    line = body[end:body.index("\n", end)]
    return block[block.index("@'\n") + 3:], line.split(" - ", 1)[1].split()


def _documented_tool_name():
    """The sample's own tool_name function, taken from the documented block and run alone."""
    import ast
    script, _ = _documented_sample()
    (node,) = [node for node in ast.parse(script).body
               if isinstance(node, ast.FunctionDef) and node.name == "tool_name"]
    namespace = {}
    module = ast.fix_missing_locations(ast.Module(body=[ast.Import(names=[ast.alias(name="re")]), node],
                                                  type_ignores=[]))
    exec(compile(module, "runbook:tool_name", "exec"), namespace)
    return namespace["tool_name"]


@pytest.mark.deterministic
@pytest.mark.parametrize("reported,logged,matches", [
    # The real Codex spelling: the answer names the server (as Codex renames it), the log the bare tool.
    ("mcp__dymon_mcp__equity__v1_get_pricing", "equity__v1_get_pricing", True),
    # Claude logs the full mcp__<server>__ name; the answer may give either form.
    ("equity__v1_get_pricing", "mcp__dymon-mcp__equity__v1_get_pricing", True),
    ("mcp__dymon-mcp__equity__v1_get_pricing", "mcp__dymon-mcp__equity__v1_get_pricing", True),
    ("equity__v1_get_pricing", "equity__v1_get_pricing", True),
    # The family component stays part of the name; other tools, empty and missing names never match.
    ("v1_get_pricing", "equity__v1_get_pricing", False),
    ("equity__v1_get_eod", "mcp__dymon-mcp__equity__v1_get_pricing", False),
    ("mcp__dymon_mcp__", "mcp__dymon-mcp__equity__v1_get_pricing", False),
    ("", "equity__v1_get_pricing", False),
    ("equity__v1_get_pricing", None, False),
])
def test_documented_sample_matches_mcp_tool_names_exactly(reported, logged, matches):
    tool_name = _documented_tool_name()
    assert (bool(tool_name(reported)) and tool_name(logged) == tool_name(reported)) is matches


@pytest.mark.fake_run
@pytest.mark.parametrize("answer_matches,reported", [
    (True, "equity__v1_get_pricing"), (True, "mcp__dymon_mcp__equity__v1_get_pricing"),
    (False, "equity__v1_get_pricing")])
def test_documented_sample_runs_and_its_checks_decide(tmp_path, short_root, monkeypatch, capsys, answer_matches,
                                                      reported):
    script, variables = _documented_sample()
    assert variables == ["$Root", "$WorkDir", "$Project", "$Transport", "$Model", "$Effort", "$Connection",
                         "$Security", "$Start", "$End", "$Table"]
    stored = [["2026-11-16", "101.250000"], ["2026-11-17", "102.500000"]]
    answer = stored if answer_matches else [["2026-11-16", "101.250000"], ["2026-11-17", "999"]]
    config = {"table": str(tmp_path / "table.json"), "answer": answer, "mcp_tool": reported}
    (tmp_path / "agent.json").write_text(json.dumps(config), encoding="utf-8")
    program = _scripted_cli(tmp_path / "bin" / "claude", (
        f"CONFIG = {str(tmp_path / 'agent.json')!r}\nHELP = {SYNTHETIC_CLAUDE_HELP!r}\n"
        f"HEADING = {TASK_DATABASE_HEADING!r}\n") + _SAMPLE_AGENT, monkeypatch)
    donor = short_root / "donor"
    _config(donor, task_database=_BINDING, provider_cli_paths={"claude_cli": str(program)},
            mcp_servers={"claude_cli": {"dymon-mcp": {"config": {"type": "http",
                                                                  "url": "https://mcp.example.invalid/mcp"}}}})
    before = (donor / ".runtime" / "config.json").read_bytes()
    readbacks = []

    def host_readback(root, sql, *, params=None, connection_factory=None):
        readbacks.append((Path(root), sql, params))
        rows = [[day, close, "equity__v1_get_pricing"]
                for day, close in json.loads(Path(config["table"]).read_text(encoding="utf-8"))]
        return {"results": [{"status": "SELECT 2", "rowcount": 2, "columns": ["price_date", "close", "source_tool"],
                             "rows": rows}]}
    monkeypatch.setattr(task_db, "run_task_database_sql", host_readback)
    monkeypatch.setattr(sys, "argv", ["-", str(donor), str(short_root / "work"), "-", "claude_cli", "claude-opus-5-5",
                                      "high", "dymon-mcp", "AAPL US Equity", "2026-11-16", "2026-11-20",
                                      "mcp_daily_close_sample"])
    if answer_matches:
        exec(compile(script, "runbook:task-database-example", "exec"), {"__name__": "__main__"})
    else:
        with pytest.raises(SystemExit, match="a check failed"):
            exec(compile(script, "runbook:task-database-example", "exec"), {"__name__": "__main__"})
    printed = capsys.readouterr().out
    checks = json.loads(printed[printed.index("== checks\n") + len("== checks\n"):].split("\n== ")[0])
    assert checks == {"descriptor_delivered": True, "prompt_names_no_database_details": True,
                      "mcp_tool_called": True, "database_command_ran": True, "rows_stored": True,
                      "agent_readback_matches_stored": answer_matches}
    (run,) = (short_root / "work").iterdir()
    (root, sql, params), = readbacks
    assert root == run / "host" and params == ["AAPL US Equity", "2026-11-16", "2026-11-20"]
    assert sql.startswith("SELECT price_date, close, source_tool FROM task_probe_data.mcp_daily_close_sample ")
    # Only the donor's CLI path, the one connection and task_database reach the new host root; the donor is unchanged.
    host_config = json.loads((run / "host" / ".runtime" / "config.json").read_text(encoding="utf-8"))
    assert set(host_config) == {"attempt_workspace_root", "task_database", "mcp_servers", "provider_cli_paths"}
    assert host_config["task_database"] == _BINDING and (donor / ".runtime" / "config.json").read_bytes() == before
    record = json.loads((run / "record.json").read_text(encoding="utf-8"))
    assert record["provider_trace"]["effective_configuration"]["task_database"]["schema"] == "task_probe_data"
