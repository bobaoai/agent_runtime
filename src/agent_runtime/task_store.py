"""One PostgreSQL table for immutable v0.3 task versions; no implicit local mirror."""
import os
import re

from .definitions import TaskDefinition, digest, json_bytes, parse_json, safe_name


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", value):
        raise ValueError("invalid PostgreSQL identifier")
    return '"' + value + '"'


def _store_name(value):
    # release_stores keys are logical bindings, not Windows file names.
    if type(value) is not str or not re.fullmatch(r"[a-z0-9_-]{1,64}", value):
        raise ValueError("invalid store name")
    return value


def task_definition_ddl(schema="runtime_definitions", *, grant_role=None):
    """Owner-run DDL. Application roles need schema USAGE and table SELECT/INSERT only."""
    namespace = _identifier(schema)
    statements = [f"CREATE SCHEMA IF NOT EXISTS {namespace}", f"""CREATE TABLE IF NOT EXISTS {namespace}.task_definition (
        task_id TEXT NOT NULL,
        task_version TEXT NOT NULL,
        definition_json TEXT NOT NULL,
        definition_sha256 TEXT NOT NULL CHECK (definition_sha256 ~ '^[0-9a-f]{{64}}$'),
        registration_order BIGINT GENERATED ALWAYS AS IDENTITY,
        PRIMARY KEY (task_id, task_version)
    )""", f"CREATE INDEX IF NOT EXISTS task_definition_latest ON {namespace}.task_definition (task_id, registration_order DESC)"]
    if grant_role is not None:
        role = _identifier(grant_role)
        statements += [f"GRANT USAGE ON SCHEMA {namespace} TO {role}",
                       f"GRANT SELECT, INSERT ON {namespace}.task_definition TO {role}"]
    return tuple(statements)


class PostgresTaskDefinitionStore:
    """Register/load v0.3 task versions through a connection factory; ordinary operations perform no DDL."""
    def __init__(self, connection_factory, *, schema="runtime_definitions"):
        self._connect = connection_factory
        self._table = _identifier(schema) + ".task_definition"

    @classmethod
    def from_dsn(cls, dsn, *, schema="runtime_definitions"):
        import psycopg
        return cls(lambda: psycopg.connect(dsn, connect_timeout=8,
                   options="-c client_encoding=UTF8 -c timezone=UTC"), schema=schema)

    def register(self, task):
        """Same content is idempotent; a changed existing version fails without UPDATE."""
        body = json_bytes(task.as_dict())
        expected = (body.decode("utf-8"), digest(body))
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(f"INSERT INTO {self._table} (task_id, task_version, definition_json, definition_sha256) "
                               "VALUES (%s, %s, %s, %s) ON CONFLICT (task_id, task_version) DO NOTHING",
                               (task.task_id, task.version, *expected))
                cursor.execute(f"SELECT definition_json, definition_sha256 FROM {self._table} "
                               "WHERE task_id=%s AND task_version=%s", (task.task_id, task.version))
                if cursor.fetchone() != expected:
                    raise ValueError("task version already exists with different content")
        return task

    def load(self, task_id, version=None):
        """Latest means greatest visible DB registration order, not semantic version order."""
        safe_name(task_id, "task_id")
        if version is not None and (not isinstance(version, str) or not version or len(version) > 128):
            raise ValueError("invalid version")
        query = f"SELECT task_version, definition_json, definition_sha256 FROM {self._table} WHERE task_id=%s"
        parameters = [task_id]
        if version is not None:
            query += " AND task_version=%s"
            parameters.append(version)
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(query + " ORDER BY registration_order DESC LIMIT 1", parameters)
                row = cursor.fetchone()
        if row is None:
            raise FileNotFoundError(f"registered PostgreSQL task {task_id} {version or '(latest)'} was not found")
        stored_version, body, sha256 = row
        task = TaskDefinition.from_dict(parse_json(body))
        if task.task_id != task_id or task.version != stored_version or task.sha256 != sha256:
            raise ValueError("stored task identity or content hash mismatch")
        return task


def postgres_task_selection(store_name, task):
    """Build a portable named-store selection pinned to one task version and content hash."""
    _store_name(store_name)
    return {"schema_version": "runtime_postgres_task_selection_v1", "store": store_name,
            "task_id": task.task_id, "version": task.version, "definition_sha256": task.sha256}


def open_task_store(root, name):
    """Resolve the existing named release-store binding; never send its DSN to a provider."""
    from .foundation.foundation_environment_setup import load_runtime_config
    from .providers import PROVIDER_ENVIRONMENT_KEYS
    from .invocation.invocation_host_platform_selection import HOST_PLATFORM
    _store_name(name)
    config = load_runtime_config(root)
    binding = config["release_stores"].get(name)
    if binding is None:
        raise ValueError("task store is not configured in release_stores")
    variable = binding["database_url_env"]
    forwarded = HOST_PLATFORM.provider_environment(os.environ, set().union(*PROVIDER_ENVIRONMENT_KEYS.values()))
    names = {key.upper() for key in forwarded}
    names.update(key.upper() for entries in config["mcp_servers"].values()
                 for entry in entries.values() for key in entry["environment_keys"])
    if variable.upper() in names:
        raise ValueError("task database variable must not be forwarded to Provider processes")
    if not os.environ.get(variable):
        raise ValueError("task database environment variable is not configured")
    return PostgresTaskDefinitionStore.from_dsn(os.environ[variable], schema=binding["schema"])
