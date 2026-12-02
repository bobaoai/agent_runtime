"""DB-API double retained from the dev24 archive behavior tests."""

import json
import hashlib

import re

from pathlib import Path

class FakeDatabaseError(Exception):
    """Shaped like a psycopg error: its message must never be echoed."""

    sqlstate = "23514"

class FakeDatabase:
    """Committed rows only; each connect() is a new connection; business rows sit beside the archive."""

    def __init__(self):
        self.archives, self.contents, self.connections = {}, {}, []
        self.business = {"supply.orders": [{"order_id": "o-1", "units": 3}]}
        self.fail_insert = None
        self.corrupt = None

    def connect(self):
        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection

    def statements(self):
        return [statement for connection in self.connections for statement in connection.statements]

class FakeConnection:
    def __init__(self, database):
        self.database, self.pending, self.statements = database, [], []
        self.read_only = self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        for table, key, row in self.pending:
            getattr(self.database, table)[key] = row
        self.pending = []

    def rollback(self):
        self.pending = []

    def close(self):
        self.closed = True

class FakeCursor:
    def __init__(self, connection):
        self.connection, self.rows = connection, []

    def execute(self, statement, parameters=()):
        connection, database = self.connection, self.connection.database
        text = " ".join(statement.split())
        connection.statements.append(text)
        if text == "SET TRANSACTION READ ONLY":
            connection.read_only = True
        elif text.startswith("INSERT INTO runtime_archive.run_archive "):
            assert not connection.read_only and parameters[0] not in database.archives
            connection.pending.append(("archives", parameters[0],
                                       (*parameters[:2], "2026-11-26T00:00:00.000000Z", *parameters[2:])))
        elif text.startswith("INSERT INTO runtime_archive.archive_content "):
            archive_id, path, size, digest, body = parameters
            if database.fail_insert:
                raise FakeDatabaseError(database.fail_insert)
            assert len(body) == size and hashlib.sha256(body).hexdigest() == digest
            connection.pending.append(("contents", (archive_id, path), (path, size, digest, body)))
        elif text.startswith("SELECT archive_id,"):
            row = database.archives.get(parameters[0])
            self.rows = [] if row is None else [row]
        elif text.startswith("SELECT content_path,"):
            self.rows = [(path, size, digest, body + b"!" if path == database.corrupt else body)
                         for (archive_id, _), (path, size, digest, body) in sorted(database.contents.items())
                         if archive_id == parameters[0]]
        else:
            raise AssertionError(f"unexpected statement: {text}")

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)

    def close(self):
        pass

FakeDatabaseError.__module__ = "psycopg.errors"
