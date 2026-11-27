"""Small, local setup shared by root-based Runtime tool entry points."""

from __future__ import annotations

import hashlib
from importlib.resources import files
import json
import os
from pathlib import Path
import re
import stat
import tempfile


_SKILLS = ("agent-runtime-registration", "agent-runtime-test-run", "agent-runtime-usage", "agent-runtime-task-data")
_HOSTS = (".agents", ".claude")
_FORMAT = "agent_runtime_setup_v1"
# Exact predecessor operator content accepted for the initial source migration.
# Names alone never authorize replacement of an existing Skill.
_LEGACY_SKILL_SHA256 = {
    "agent-runtime-registration": frozenset({
        "7b6a34f87164201ddd420ce3f0e9dcefb98e7d8c2a393e8d36f558eef8a7458a",
        # 0.2.0.dev7 packaged content, replaced when the Test Run rename lands.
        "a7627eb1d9ce3f5fd99776f6fc95c9fa51a734ef8ce118173a6ef51c5699def6",
    }),
}
# Operator Skills no longer shipped. Only their exact packaged content, or the
# hash recorded by the previous setup, is removed; anything else is local work.
_RETIRED_SKILL_SHA256 = {
    "agent-runtime-evaluation": frozenset({
        "9ae353b814fdc10d96b8dea61c9996ca8dee229f0aac0f8bec8638de4f0f7059",
    }),
}


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _is_junction(path: Path) -> bool:
    """True for a Windows junction, which ``Path.is_symlink()`` does not report."""
    try:
        return getattr(path.lstat(), "st_reparse_tag", 0) == 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False


def _target(root: Path, *parts: str) -> Path:
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink() or _is_junction(path):
            raise ValueError(f"Runtime setup target is a symlink: {path}")
    return path


def _read(path: Path) -> bytes | None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise ValueError(f"Runtime setup target is not a regular file: {path}")
    return path.read_bytes()


def _write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


_MCP_NAME = re.compile(r"^[a-z0-9_-]{1,64}$")
_ENVIRONMENT_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_RESERVED_MCP_NAMES = frozenset({"runtime_commands", "runtime_tools"})


def validate_mcp_connection_entries(entries) -> dict[str, dict]:
    """Validate the shape of host-selected MCP connections for one transport.

    ``entries`` maps a connection name (``[a-z0-9_-]{1,64}``, not a Runtime
    extension name) to ``{"config": {...}, "environment_keys": [...]}``. The
    config is a JSON object in the CLI's native form and is not interpreted
    here; environment_keys name host variables whose values stay in the host
    environment. Returns a private deep copy. Transport-specific field rules
    belong to the selected Adapter.
    """
    if type(entries) is not dict:
        raise ValueError("mcp_servers entries must map connection names to objects")
    result = {}
    for name, entry in entries.items():
        if type(name) is not str or not _MCP_NAME.fullmatch(name) or name in _RESERVED_MCP_NAMES:
            raise ValueError(f"MCP connection name {name!r} is not accepted")
        if type(entry) is not dict or set(entry) - {"config", "environment_keys"} or "config" not in entry:
            raise ValueError(f"MCP connection {name} needs config and optional environment_keys")
        config, keys = entry["config"], entry.get("environment_keys", [])
        if type(config) is not dict:
            raise ValueError(f"MCP connection {name}: config must be a JSON object")
        if type(keys) is not list or any(type(key) is not str or not _ENVIRONMENT_KEY.fullmatch(key) for key in keys):
            raise ValueError(f"MCP connection {name}: environment_keys must be environment variable names")
        result[name] = {"config": json.loads(json.dumps(config)), "environment_keys": list(dict.fromkeys(keys))}
    return result


_RELEASE_STORE_SCHEMA = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def validate_release_store_entries(entries) -> dict[str, dict]:
    """Validate the host's named PostgreSQL release-store locators.

    ``entries`` maps a store name (``[a-z0-9_-]{1,64}``) to
    ``{"database_url_env": VAR, "schema": SCHEMA}``: the name of the host
    environment variable that holds the DSN and the existing release schema.
    The DSN value itself never appears in configuration; it stays in the host
    environment and is read only by the code that opens the store. Returns a
    private copy. Whether a Provider would inherit the variable is checked by
    the execution entry that consumes it.
    """
    if type(entries) is not dict:
        raise ValueError("release_stores must map store names to objects")
    result = {}
    for name, entry in entries.items():
        if type(name) is not str or not _MCP_NAME.fullmatch(name):
            raise ValueError(f"release store name {name!r} is not accepted")
        if type(entry) is not dict or set(entry) != {"database_url_env", "schema"}:
            raise ValueError(f"release store {name} needs exactly database_url_env and schema")
        variable, schema = entry["database_url_env"], entry["schema"]
        if type(variable) is not str or not _ENVIRONMENT_KEY.fullmatch(variable):
            raise ValueError(f"release store {name}: database_url_env must be an environment variable name")
        if type(schema) is not str or not _RELEASE_STORE_SCHEMA.fullmatch(schema):
            raise ValueError(f"release store {name}: schema must be a lowercase PostgreSQL identifier")
        result[name] = {"database_url_env": variable, "schema": schema}
    return result


_RUN_ARCHIVE_FIELDS = frozenset({"host", "port", "database", "user", "schema", "password_credential"})
_CREDENTIAL_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")


def _postgres_binding(entry, label: str) -> dict:
    """Check one central PostgreSQL binding (the run_archive fields); errors name ``label``."""
    if type(entry) is not dict or set(entry) != _RUN_ARCHIVE_FIELDS:
        raise ValueError(f"{label} needs exactly host, port, database, user, schema and password_credential")
    for name in ("host", "database", "user"):
        value = entry[name]
        if type(value) is not str or not value.strip() or "\x00" in value or len(value.encode("utf-8")) > 255:
            raise ValueError(f"{label} {name} must be a non-empty string")
    port = entry["port"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError(f"{label} port must be an integer from 1 to 65535")
    if type(entry["schema"]) is not str or not _RELEASE_STORE_SCHEMA.fullmatch(entry["schema"]):
        raise ValueError(f"{label} schema must be a lowercase PostgreSQL identifier")
    if type(entry["password_credential"]) is not str or not _CREDENTIAL_NAME.fullmatch(entry["password_credential"]):
        raise ValueError(f"{label} password_credential must be a central credential name")
    return dict(entry)


def validate_run_archive_binding(entry) -> dict | None:
    """Validate the host's one central Runtime run-archive binding, or None when absent.

    ``entry`` is ``{"host", "port", "database", "user", "schema",
    "password_credential"}``: the existing central PostgreSQL server, database
    and application role, the Runtime archive schema, and the name of the
    central credential that holds that role's password. Only the name is
    configured; the password is read privately by the code that opens the
    archive. This binding is separate from release_stores, which locate
    registered definitions. Returns a private copy.
    """
    if entry is None:
        return None
    return _postgres_binding(entry, "run_archive")


def validate_task_database_binding(entry) -> dict:
    """Validate the host's optional task database binding for native project Agents.

    ``entry`` has exactly the run_archive fields: the existing PostgreSQL
    server, database and ordinary application role, the schema the host
    assigned to task data, and the name of the central credential that holds
    the role's password (never the password). It is separate from run_archive
    (Runtime run records) and release_stores (registered definitions) and never
    falls back to either. The host owns the schema and the role's privileges;
    Runtime creates no schema, role or grant. Returns a private copy.
    """
    return _postgres_binding(entry, "task_database")


def load_runtime_config(root: Path) -> dict[str, object]:
    """Read optional host resource defaults from root/.runtime/config.json.

    Args:
        root: Host configuration root, never a model read grant. The optional
            JSON object accepts provider_cli_paths, read_only_dependencies,
            attempt_workspace_root, mcp_servers, release_stores and run_archive.
            provider_cli_paths maps
            claude_cli, codex_cli or antigravity_cli to executable paths; read_only_dependencies is
            a list of trusted dependency directory paths; attempt_workspace_root
            is where this root's Attempt folders are retained (default
            root/.runtime/attempt_workspaces); mcp_servers maps claude_cli or
            codex_cli to the host's selectable MCP connections (see
            validate_mcp_connection_entries). A Module receives only the
            connections it declares. release_stores names the host's existing
            PostgreSQL release stores by DSN environment-variable name and
            schema (see validate_release_store_entries), so an operator selects
            a store by name instead of assembling its locator. run_archive is
            the one central database binding where agent-runtime-archive saves
            finished Test Runs (see validate_run_archive_binding). task_database
            is the optional, separate PostgreSQL database and schema that a
            native_project Agent uses for task data through agent-runtime-task-db
            (see validate_task_database_binding). Relative
            locators are resolved against root. Tilde is not expanded.
    Returns:
        A new dictionary with provider_cli_paths (a mapping to Path values),
        read_only_dependencies (a tuple of Path values), attempt_workspace_root
        (a Path), mcp_servers (transport to validated entries),
        release_stores (name to validated locator) and run_archive (the
        validated binding, or None when not configured). task_database (the
        validated binding) is present only when it is configured, so read it
        with .get("task_database"). A missing
        config file supplies these defaults. Locators are normalized here; the execution
        consumer checks the existence and type of resources it actually selects.
        Unused provider/dependency defaults never open resources or add tools.
    Raises:
        ValueError: Malformed JSON, unknown fields/providers, duplicate keys,
            empty locators, invalid field types, or a non-regular config path.
        OSError: Native file access failure; no alternate config is searched.
    Effects:
        Reads this one file only and writes nothing. Does not run setup, choose
        a model/Profile, read credentials, probe executables, connect to PG, or
        discover material. Explicit execution arguments take precedence: a
        dependency tuple overrides the default, including an explicitly empty
        tuple; None selects these defaults. A program argument overrides only
        the chosen transport's locator. External stores remain explicit API
        objects, not implicit connections from this configuration.
    """
    root = Path(root).resolve()
    return _parse_runtime_config(root, _read(_target(root, ".runtime", "config.json")))


def _parse_runtime_config(root: Path, body: bytes | None) -> dict[str, object]:
    """The load_runtime_config result for these config bytes (None: no file) under a resolved root."""
    default_workspaces = root / ".runtime" / "attempt_workspaces"
    if body is None:
        return {"provider_cli_paths": {}, "read_only_dependencies": (),
                "attempt_workspace_root": default_workspaces, "mcp_servers": {}, "release_stores": {},
                "run_archive": None}

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate Runtime config key")
            result[key] = value
        return result

    document = json.loads(body, object_pairs_hook=unique_object)
    allowed = {"provider_cli_paths", "read_only_dependencies", "attempt_workspace_root", "mcp_servers",
               "release_stores", "run_archive", "task_database"}
    if type(document) is not dict or set(document) - allowed:
        raise ValueError("Runtime config accepts only provider_cli_paths, read_only_dependencies, "
                         "attempt_workspace_root, mcp_servers, release_stores, run_archive and task_database")
    mcp_servers = document.get("mcp_servers", {})
    if type(mcp_servers) is not dict or set(mcp_servers) - {"claude_cli", "codex_cli"}:
        raise ValueError("mcp_servers must map claude_cli/codex_cli to connection entries")
    providers = document.get("provider_cli_paths", {})
    dependencies = document.get("read_only_dependencies", [])
    if type(providers) is not dict or set(providers) - {"claude_cli", "codex_cli", "antigravity_cli"}:
        raise ValueError("provider_cli_paths must map claude_cli/codex_cli/antigravity_cli to resource locators")
    if type(dependencies) is not list:
        raise ValueError("read_only_dependencies must be a list of directory locators")

    def locator(value):
        if type(value) is not str or not value.strip() or "\x00" in value:
            raise ValueError("Runtime resource locator must be a non-empty path")
        path = Path(value)
        return Path(os.path.abspath(path if path.is_absolute() else root / path))

    workspaces = document.get("attempt_workspace_root")
    result = {"provider_cli_paths": {key: locator(value) for key, value in providers.items()},
              "read_only_dependencies": tuple(locator(value) for value in dependencies),
              "attempt_workspace_root": default_workspaces if workspaces is None else locator(workspaces),
              "mcp_servers": {transport: validate_mcp_connection_entries(entries)
                              for transport, entries in mcp_servers.items()},
              "release_stores": validate_release_store_entries(document.get("release_stores", {})),
              "run_archive": validate_run_archive_binding(document.get("run_archive"))}
    if "task_database" in document:  # Present only when configured; no-binding results keep their keys.
        result["task_database"] = validate_task_database_binding(document["task_database"])
    return result


def _remove(path: Path) -> None:
    path.unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except OSError:
        pass


def setup_runtime(root: Path) -> tuple[Path, ...]:
    """Check one host root and fill in missing Runtime setup resources.

    Called by the registration/load CLIs after argument parsing and by the
    Test Run API before definition preparation, ahead of the requested operation. Hosts may also call it as part of
    their setup. A ready environment performs bounded local reads and no writes;
    there is no separate Skill installation command.

    Args:
        root: Explicit host directory, interpreted as a pathlib path. Tilde is
            not expanded here; a shell may expand it before calling a CLI.
            Creates .runtime when missing and places
            the four bundled Skills (the operator Skills agent-runtime-registration,
            agent-runtime-test-run and agent-runtime-usage, and
            agent-runtime-task-data for a configured task_database) in .agents/skills
            and .claude/skills. A root prepared by an earlier version receives
            a new Skill on its next setup; the others are upgraded only when
            they still hold the content recorded in .runtime/setup.json.
            A retired agent-runtime-evaluation Skill with exactly its packaged
            content or its previously recorded hash is removed after the
            replacement Skill is written.
            It is neither a model read root nor a model or database binding.
    Returns:
        Paths actually written or removed, or an empty tuple when setup is already current.
        Existing tool stdout remains the original operation's result.
    Raises:
        ValueError: Invalid setup metadata, a non-regular file or symlink in a managed target path,
            or locally changed/unknown same-name Skill content, including a
            changed retired Skill. The target is included in the error; resolve
            that content with its owner. Nothing is written when this happens.
        OSError: Missing package resources or native file failure. Some setup
            writes may have completed; repeat setup with the same installed
            package to finish preparation, not the model operation blindly.
    Effects:
        Reads only four packaged Skill files, eight fixed host Skill files, two
        retired host Skill files and
        .runtime/setup.json. The latter records its format and last installed
        Skill SHA-256 values, covering raw UTF-8 file bytes, not Module identity.
        Preserves registered module/workflow definitions and all other Skills.
        Known predecessor content or unchanged managed content may be upgraded;
        unknown local content is never overwritten by name alone.
        Preflights targets before writing, writes new Skills, then removes
        managed retired Skill files and their emptied folders, and writes setup
        metadata last. Metadata still naming a retired Skill is readable.
        Partial preparation is recoverable with the same package; a retired
        Skill left under new metadata is still recognized by its exact hash. The host serializes setup on one root; there is no
        cross-process transaction, lock, history, credential or request service.
        Does not scan a workspace/catalog, connect to PG, call/login a provider,
        change models, install software, or validate business object inputs.
        Import and CLI help do not initialize a host environment.
    """
    root = Path(root).resolve()
    if root.exists() and not root.is_dir():
        raise NotADirectoryError(f"Runtime setup root is not a directory: {root}")
    package = files("agent_runtime")
    resources = {name: package.joinpath("skills", name, "SKILL.md").read_bytes() for name in _SKILLS}
    hashes = {name: _digest(body) for name, body in resources.items()}
    state_path = _target(root, ".runtime", "setup.json")
    before_state = _read(state_path)
    previous = {}
    if before_state is not None:
        try:
            state = json.loads(before_state)
            previous = state["skill_sha256"]
            if (set(state) != {"format", "skill_sha256"} or state["format"] != _FORMAT
                    or not isinstance(previous, dict) or set(previous) - set(_SKILLS) - set(_RETIRED_SKILL_SHA256)
                    or any(not isinstance(value, str) or len(value) != 64
                           or any(char not in "0123456789abcdef" for char in value)
                           for value in previous.values())):
                raise ValueError("invalid setup fields")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid Runtime setup metadata: {state_path}") from exc
    pending = []
    for host in _HOSTS:
        for name, content in resources.items():
            path = _target(root, host, "skills", name, "SKILL.md")
            before = _read(path)
            if before is not None and before != content:
                digest = _digest(before)
                if digest != previous.get(name) and digest not in _LEGACY_SKILL_SHA256.get(name, ()):
                    raise ValueError(f"Runtime setup found local Skill content: {path}")
            if before != content:
                pending.append((path, before, content))
    removals = []
    for host in _HOSTS:
        for name, accepted in _RETIRED_SKILL_SHA256.items():
            path = _target(root, host, "skills", name, "SKILL.md")
            before = _read(path)
            if before is None:
                folder = path.parent
                if folder.is_dir() and not folder.is_symlink() and not any(folder.iterdir()):
                    removals.append((path, None))
                continue
            digest = _digest(before)
            if digest not in accepted and digest != previous.get(name):
                raise ValueError(f"Runtime setup found local content in a retired Skill: {path}")
            removals.append((path, before))
    state_content = (json.dumps({"format": _FORMAT, "skill_sha256": hashes}, sort_keys=True,
                               indent=2) + "\n").encode()
    state = None
    if before_state != state_content:
        state = (state_path, before_state, state_content)
    written = []
    for path, before, content in pending:
        _target(root, *path.relative_to(root).parts)
        if _read(path) != before:
            raise ValueError(f"Runtime setup target changed during preparation: {path}")
        _write(path, content)
        written.append(path)
    for path, before in removals:
        _target(root, *path.relative_to(root).parts)
        if _read(path) != before:
            raise ValueError(f"Runtime setup target changed during preparation: {path}")
        _remove(path)
        written.append(path)
    if state is not None:
        path, before, content = state
        _target(root, *path.relative_to(root).parts)
        if _read(path) != before:
            raise ValueError(f"Runtime setup target changed during preparation: {path}")
        _write(path, content)
        written.append(path)
    return tuple(written)
