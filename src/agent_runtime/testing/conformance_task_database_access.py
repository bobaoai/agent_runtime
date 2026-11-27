"""Run one task SQL file against the host's configured task database and print the results.

agent-runtime-task-db is the entry a native_project Agent uses for business or
task data in the PostgreSQL database and schema its host configured as
task_database in root/.runtime/config.json. Each call opens one new
connection, runs the SQL (with optional JSON parameters bound natively by
psycopg) in one transaction, commits when every statement succeeds and rolls
back otherwise, then prints the columns, rows and row counts as JSON.

This is task data, not the Runtime run archive: it never reads or writes
run_archive or release_stores, and Runtime creates no schema, role or grant.
The host owns the schema and the role's privileges; search_path names the
configured schema only so unqualified names land there. There is no SQL
parser, table registry, query service or scheduler. The password is read for
each connection through the installed central credential client, used only by
that connection and never printed, logged or recorded.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import decimal
import json
import math
from pathlib import Path
import sys
from typing import Any, Callable
import uuid

from ..foundation.foundation_environment_setup import load_runtime_config
from ..foundation.foundation_json_encoding import write_stdout_line
from .conformance_test_run_archiving import RunArchiveCredentialError, _psycopg, _read_password_credential


TASK_DATABASE_SKILL = "agent-runtime-task-data"
TASK_DATABASE_RESULT_SCHEMA_VERSION = "runtime_task_database_result_v1"
_MODULE = "agent_runtime.testing.conformance_task_database_access"


class TaskDatabaseCredentialError(RuntimeError):
    """The central credential client did not return the task database password; carries only its error code."""

    def __init__(self, error_code: str):
        self.error_code = error_code
        super().__init__(f"central credential client failed: {error_code}")


class TaskDatabaseConnectionError(RuntimeError):
    """The database refused or could not open the connection; carries only the SQLSTATE, if the server sent one."""

    def __init__(self, sqlstate: str | None):
        self.sqlstate = sqlstate
        super().__init__("task database connection failed" + (f" (SQLSTATE {sqlstate})" if sqlstate else ""))


def _binding(root: Path) -> dict:
    binding = load_runtime_config(Path(root)).get("task_database")
    if binding is None:
        raise ValueError("root/.runtime/config.json has no task_database binding; the host adds the task "
                         "database's host, port, database, user, schema and password_credential")
    return binding


def task_database_descriptor(root: Path) -> dict | None:
    """The startup descriptor a native_project Agent receives, or None when root configures no task_database.

    Returns {"command", "database", "schema", "skill"}: command is the exact
    argv prefix that runs agent-runtime-task-db with the current Runtime
    Python and this root (the Agent appends --sql-file and optionally
    --params-file); database and schema are the configured names; skill is
    the path of the packaged agent-runtime-task-data SKILL.md. Host, port,
    user, credential name, password and DSN are never included. Reads the
    config only; opens no connection.
    """
    root = Path(root).resolve()
    binding = load_runtime_config(root).get("task_database")
    if binding is None:
        return None
    skill = Path(__file__).resolve().parents[1] / "skills" / TASK_DATABASE_SKILL / "SKILL.md"
    if not skill.is_file():
        raise FileNotFoundError(f"packaged Skill {TASK_DATABASE_SKILL} is missing from this installation: {skill}")
    return {"command": [str(Path(sys.executable).absolute()), "-m", _MODULE, "--root", str(root)],
            "database": binding["database"], "schema": binding["schema"], "skill": str(skill)}


def _connect(binding: dict):
    psycopg = _psycopg()
    try:
        password = _read_password_credential(binding["password_credential"])
    except RunArchiveCredentialError as exc:
        raise TaskDatabaseCredentialError(exc.error_code) from None
    try:
        # The schema is a validated lowercase identifier, so this native setting needs no quoting.
        return psycopg.connect(host=binding["host"], port=binding["port"], dbname=binding["database"],
                               user=binding["user"], password=password, connect_timeout=8,
                               options=f"-c client_encoding=UTF8 -c timezone=UTC -c search_path={binding['schema']}")
    except psycopg.Error as exc:
        # libpq messages name the server and role; only the SQLSTATE leaves this function.
        raise TaskDatabaseConnectionError(getattr(exc, "sqlstate", None)) from None


def _parameters(params):
    """JSON parameters as psycopg binds them: objects and arrays holding objects become jsonb, the rest adapt natively."""
    if params is None:
        return None
    if type(params) not in (list, dict):
        raise ValueError("params must be a JSON array (for %s placeholders) or object (for %(name)s placeholders)")
    from psycopg.types.json import Jsonb

    def value(item):
        if type(item) is dict or (type(item) is list and any(type(element) is dict for element in item)):
            return Jsonb(item)
        return item
    if type(params) is dict:
        return {key: value(item) for key, item in params.items()}
    return [value(item) for item in params]


def _json_value(value):
    """One result value as JSON: exact text for Decimal, ISO text for times, {"base64": ...} for bytes."""
    if value is None or type(value) in (bool, int, str):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else str(value)
    if isinstance(value, decimal.Decimal):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"base64": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, (uuid.UUID, datetime.timedelta)):
        return str(value)
    return str(value)


def run_task_database_sql(root: Path, sql: str, *, params=None,
                          connection_factory: Callable[[], Any] | None = None) -> dict:
    """Run SQL in the configured task database in one transaction and return its results.

    Args:
        root: Host root whose .runtime/config.json has task_database.
        sql: The statements. Without params several statements separated by
            semicolons may run; with params, one statement whose placeholders
            are %s (params is a JSON array) or %(name)s (params is an object),
            bound by psycopg on the server, never formatted into the text.
            A literal % in a statement with params is written %%.
        params: None, a list or a dict of JSON values. A JSON object value,
            or an array holding objects, is sent as jsonb (so
            jsonb_to_recordset(%s) expands rows); other arrays become
            PostgreSQL arrays; null, booleans, numbers and strings adapt
            natively (cast with ::type in SQL where the column needs it).
        connection_factory: Test seam returning a DB-API connection; None opens
            the configured binding with the central credential client.
    Returns:
        {"schema_version", "database", "schema", "committed": True, "results"}:
        one result per statement with status (the server's command tag),
        rowcount, columns (names, or None when the statement returns no rows)
        and rows (lists of JSON values, or None). Decimal values are exact
        text, dates and times ISO 8601 text, bytes {"base64": text}, json and
        jsonb their JSON value.
    Raises:
        ValueError: No task_database binding, empty SQL or invalid params.
        TaskDatabaseCredentialError: The credential client failed (its error code only).
        TaskDatabaseConnectionError: The connection could not be opened (SQLSTATE only).
        Exception: The database error of a statement; the transaction is rolled back.
    Effects:
        One new connection per call; the configured role's privileges decide
        what is allowed. Commits only when every statement succeeded.
    """
    binding = _binding(root)
    if type(sql) is not str or not sql.strip():
        raise ValueError("sql must be non-empty text")
    bound = _parameters(params)
    connection = connection_factory() if connection_factory is not None else _connect(binding)
    try:
        cursor = connection.cursor()
        results = []
        try:
            cursor.execute(sql, bound)
            while True:
                columns = None if cursor.description is None else [column.name for column in cursor.description]
                rows = None if columns is None else [[_json_value(value) for value in row] for row in cursor.fetchall()]
                results.append({"status": cursor.statusmessage, "rowcount": cursor.rowcount,
                                "columns": columns, "rows": rows})
                if not cursor.nextset():
                    break
        finally:
            cursor.close()
        connection.commit()
    except BaseException:
        try:
            connection.rollback()
        except Exception:  # A broken connection discards the transaction; the original error is the result.
            pass
        raise
    finally:
        connection.close()
    return {"schema_version": TASK_DATABASE_RESULT_SCHEMA_VERSION, "database": binding["database"],
            "schema": binding["schema"], "committed": True, "results": results}


def _read_text(path: Path) -> str:
    """Read a file written by an editor, Python or PowerShell (UTF-8 with or without BOM, or UTF-16)."""
    data = Path(path).read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def _error(exc: BaseException) -> dict:
    """Error facts for the Agent: the statement error's own server diagnostics, never connection details."""
    diagnostic = getattr(exc, "diag", None)
    database = (type(exc).__module__ or "").split(".")[0] == "psycopg"
    return {"error_type": type(exc).__name__, "error_code": getattr(exc, "error_code", None),
            "sqlstate": getattr(exc, "sqlstate", None),
            "message": (getattr(diagnostic, "message_primary", None) or str(exc)) if database else str(exc),
            "detail": getattr(diagnostic, "message_detail", None) if database else None,
            "hint": getattr(diagnostic, "message_hint", None) if database else None,
            "committed": False}


def build_parser() -> argparse.ArgumentParser:
    """The agent-runtime-task-db grammar."""
    parser = argparse.ArgumentParser(
        prog="agent-runtime-task-db",
        description=("Run one SQL file against the task database configured as task_database in "
                     "root/.runtime/config.json, in one transaction (commit on success, rollback on error), and "
                     "print columns, rows and row counts as JSON. For task data, not Runtime run archives."))
    parser.add_argument("--root", type=Path, required=True, help="Host root whose config has task_database.")
    parser.add_argument("--sql-file", type=Path, required=True,
                        help="UTF-8 SQL file: several statements, or one statement with placeholders.")
    parser.add_argument("--params-file", type=Path,
                        help="JSON array for positional placeholders, or object for named placeholders.")
    return parser


def main(argv=None) -> int:
    """Run agent-runtime-task-db; print the result JSON on stdout.

    Exit 0: committed; stdout is the run_task_database_sql result. Exit 1:
    nothing committed; stderr is one JSON object with error_type, error_code
    (credential client failures), sqlstate, message, detail and hint (server
    diagnostics of a failed statement; connection failures give only the
    SQLSTATE) and committed false. Exit 2: invalid arguments or unreadable files.
    """
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        sql = _read_text(args.sql_file)
        params = None if args.params_file is None else json.loads(_read_text(args.params_file))
    except (OSError, UnicodeError, ValueError) as exc:
        parser.error(f"cannot read the SQL or parameter file: {exc}")
    try:
        document = run_task_database_sql(args.root, sql, params=params)
    except KeyboardInterrupt:
        print(json.dumps({"error_type": "KeyboardInterrupt", "message": "interrupted", "committed": False}),
              file=sys.stderr)
        return 130
    except Exception as exc:
        print(json.dumps(_error(exc), ensure_ascii=False), file=sys.stderr)
        return 1
    # The transaction is committed: the result is written as UTF-8 bytes so it cannot fail on the code page.
    write_stdout_line(json.dumps(document, ensure_ascii=False, allow_nan=False))
    return 0


__all__ = [
    "TASK_DATABASE_SKILL",
    "TaskDatabaseConnectionError",
    "TaskDatabaseCredentialError",
    "run_task_database_sql",
    "task_database_descriptor",
]


if __name__ == "__main__":
    raise SystemExit(main())
