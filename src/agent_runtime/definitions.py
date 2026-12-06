"""Versioned task definitions. Registration never selects a model or starts a task."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import hashlib
import errno
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from urllib.parse import quote

PRESETS = ("structured_output", "file_review", "code_change", "mcp_data")


def json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def parse_json(body):
    def invalid(value):
        raise ValueError(f"non-finite JSON value: {value}")
    def finite_float(value):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else invalid(value)
    return json.loads(body, parse_constant=invalid, parse_float=finite_float)


def read_json(path):
    return parse_json(Path(path).read_bytes())


def atomic_write(path: Path, body: bytes) -> None:
    """Replace one owned file only after its full bytes have been flushed."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(6):
            try:
                if os.name == "nt":
                    from .invocation.invocation_windows_directory_preparation import replace_file
                    replace_file(Path(temporary), path)
                else:
                    os.replace(temporary, path)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 5:
                    raise
                # Windows indexers/AV can briefly open an owned record without
                # FILE_SHARE_DELETE. Keep the old complete file until replacement.
                time.sleep(0.02)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def safe_name(value: str, label="name") -> str:
    if (type(value) is not str or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", value)
            or value.endswith((".", " ")) or value.split(".")[0].upper() in
            {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}):
        raise ValueError(f"invalid {label}")
    return value


def ordinary_path(path: Path, *, root: Path | None = None) -> Path:
    """Check the selected endpoint, or every segment below an explicit root.

    Host ancestors and cloud hydration tags do not imply an escaping path.
    Symlinks/junctions inside the selected scope remain forbidden.
    """
    path = Path(path).absolute()
    checked = [path]
    if root is not None:
        root = Path(root).absolute()
        try:
            relative = path.relative_to(root)
        except ValueError:
            raise ValueError("selected path leaves its source directory") from None
        if ".." in relative.parts:
            raise ValueError("selected path leaves its source directory")
        checked = [root.joinpath(*relative.parts[:index]) for index in range(1, len(relative.parts) + 1)]
    for part in checked:
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in {0xA0000003, 0xA000000C}:
            raise ValueError(f"symlink or junction in selected path: {part}")
    resolved = path.resolve(strict=True)
    if root is not None and not resolved.is_relative_to(Path(root).resolve(strict=True)):
        raise ValueError("selected path leaves its source directory")
    return resolved


@contextmanager
def exclusive_file(path: Path, *, busy_message=None):
    from .invocation.invocation_host_platform_selection import HOST_PLATFORM
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(path):
        ordinary_path(path)
    with path.open("a+b") as stream:
        try:
            HOST_PLATFORM.acquire_lease_lock(stream)
        except OSError as exc:
            if busy_message and exc.errno in {errno.EACCES, errno.EAGAIN}:
                raise RuntimeError(busy_message) from exc
            raise
        try:
            yield
        finally:
            HOST_PLATFORM.release_lease_lock(stream)


@dataclass(frozen=True)
class TaskDefinition:
    """Immutable definition of one versioned task.

    A definition binds prompt text, JSON Schema Draft 2020-12 input/output
    contracts, an execution preset (``structured_output``, ``file_review``,
    ``code_change``, or ``mcp_data``), optional MCP connection names (required
    only for ``mcp_data``), and an output constraint mode. It never selects a
    provider, model, effort, or host credential.
    """

    task_id: str
    version: str
    prompt: str
    input_schema: dict
    output_schema: dict
    preset: str = "structured_output"
    mcp_connections: tuple[str, ...] = ()
    output_mode: str = "native_structured_output"
    metadata: dict = field(default_factory=dict)

    def validate(self):
        """Validate identifiers, preset/MCP pairing, local-only JSON Schemas, and JSON serializability."""
        from jsonschema import Draft202012Validator
        safe_name(self.task_id, "task_id")
        if not isinstance(self.version, str) or not self.version.strip() or len(self.version) > 128 or any(c in self.version for c in "\x00\r\n"):
            raise ValueError("version must be a non-empty bounded string")
        if not isinstance(self.prompt, str) or not self.prompt.strip():
            raise ValueError("task prompt is required")
        if self.preset not in PRESETS or self.output_mode not in {"native_structured_output", "prompt_only_json"}:
            raise ValueError("unsupported task preset or output mode")
        if bool(self.mcp_connections) != (self.preset == "mcp_data"):
            raise ValueError("mcp_data requires selected connections; other presets do not accept them")
        for name in self.mcp_connections:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
                raise ValueError("invalid MCP connection name")
        for schema in (self.input_schema, self.output_schema):
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise ValueError("task input and output schemas must describe JSON objects")
            Draft202012Validator.check_schema(schema)
            from .foundation.foundation_schema_traversal import iter_json_schema_nodes
            for _, node in iter_json_schema_nodes(schema):
                if "$ref" in node and not node["$ref"].startswith("#"):
                    raise ValueError("task schemas must include their referenced definitions locally")
        json_bytes(asdict(self))

    def as_dict(self):
        self.validate()
        return json.loads(json_bytes(asdict(self)))

    @property
    def sha256(self):
        return digest(json_bytes(self.as_dict()))

    @classmethod
    def from_dict(cls, document):
        values = dict(document)
        values["mcp_connections"] = tuple(values.get("mcp_connections", ()))
        task = cls(**values)
        task.validate()
        return task


def register_task(root: Path, task: TaskDefinition) -> dict:
    """Persist one immutable task version under ``root/.runtime/tasks/<task_id>/``.

    Re-registering the exact same version and content is an idempotent no-op.
    Changed content under an existing version raises ``ValueError``. Never
    selects a model or starts a provider.

    Returns:
        Dict with ``task``, ``path``, and ``selection`` (``runtime_task_selection_v1``).
    """
    task.validate()
    directory = Path(root).resolve() / ".runtime" / "tasks" / task.task_id
    with exclusive_file(directory.parent / (task.task_id + ".lock")):
        path = directory / ("v_" + quote(task.version, safe="") + ".json")
        if path.exists():
            existing = read_json(ordinary_path(path))
            if existing.get("definition_sha256") != task.sha256 or existing.get("definition") != task.as_dict():
                raise ValueError("task version already exists with different content")
        else:
            versions = [read_json(p) for p in directory.glob("*.json")]
            document = {"schema_version": "runtime_task_definition_v1", "definition": task.as_dict(),
                        "definition_sha256": task.sha256,
                        "registration_order": max((v.get("registration_order", 0) for v in versions), default=0) + 1}
            atomic_write(path, json_bytes(document) + b"\n")
        return {"task": task.as_dict(), "path": str(path), "selection": task_selection(root, task)}


def task_selection(root, task):
    """Build a ``runtime_task_selection_v1`` reference binding root, task_id, version, and definition SHA-256."""
    return {"schema_version": "runtime_task_selection_v1", "root": str(Path(root).resolve()),
            "task_id": task.task_id, "version": task.version, "definition_sha256": task.sha256}


def load_task(root: Path, task_id: str, version: str | None = None) -> TaskDefinition:
    """Load and hash-verify a registered task version (or the latest registered version when ``version`` is None).

    Reads v0.3 tasks under ``.runtime/tasks/<task_id>/`` first, then falls back
    read-only to frozen legacy dev24 ``.runtime/workflow`` and ``.runtime/module``
    records without migrating them.
    """
    safe_name(task_id, "task_id")
    if version is not None and (not isinstance(version, str) or not version or len(version) > 128):
        raise ValueError("invalid version")
    root = Path(root).resolve()
    directory = root / ".runtime" / "tasks" / task_id
    paths = [directory / ("v_" + quote(version, safe="") + ".json")] if version else list(directory.glob("*.json"))
    documents = [read_json(ordinary_path(p, root=root)) for p in paths if p.is_file()]
    if documents:
        document = max(documents, key=lambda item: item["registration_order"])
        task = TaskDefinition.from_dict(document["definition"])
        if (document["schema_version"] != "runtime_task_definition_v1" or task.task_id != task_id
                or (version is not None and task.version != version) or task.sha256 != document["definition_sha256"]):
            raise ValueError("stored task identity or content hash mismatch")
        return task
    from .legacy import read_legacy_task
    for kind in ("workflow", "module"):
        directory = root / ".runtime" / kind / task_id
        paths = [directory / (quote(version, safe="") + ".json")] if version else list(directory.glob("*.json"))
        candidates = [read_json(ordinary_path(p, root=root)) for p in paths if p.is_file()]
        if candidates:
            return read_legacy_task(max(candidates, key=lambda item: item["registration_order"]))
    raise FileNotFoundError(f"registered task {task_id} {version or '(latest)'} was not found")


def load_selection(root, selection):
    """Load an exact task selection: local/legacy selections bind a root; PG selections bind a named store and hash."""
    document = read_json(selection) if not isinstance(selection, dict) else selection
    if document.get("schema_version") == "runtime_postgres_task_selection_v1":
        from .task_store import open_task_store
        task = open_task_store(root, document["store"]).load(document["task_id"], document["version"])
        if task.sha256 != document["definition_sha256"]:
            raise ValueError("selected task definition differs from stored content")
        return task
    if os.path.normcase(document["root"]) != os.path.normcase(str(Path(root).resolve())):
        raise ValueError("definition selection belongs to another root")
    if document["schema_version"] == "runtime_task_selection_v1":
        task = load_task(root, document["task_id"], document["version"])
        if task.sha256 != document["definition_sha256"]:
            raise ValueError("selected task definition differs from stored content")
        return task
    if document.get("schema_version") == "runtime_definition_selection_v1":
        if document.get("release_store"):
            from .legacy import load_postgres_task
            return load_postgres_task(root, document)
        task = load_task(root, document["workflow_id"], document["workflow_version"])
        for key in ("workflow_release_ref", "workflow_release_sha256", "module_release_ref", "module_release_sha256"):
            if task.metadata.get(key) != document[key]:
                raise ValueError("legacy selection differs from stored definition")
        return task
    raise ValueError("unsupported definition selection format")


def load_raw_definition(root, subject_id, version=None, *, kind="task"):
    """Read old definitions even when their execution model has been retired."""
    safe_name(subject_id, "definition id")
    root = Path(root).resolve()
    kinds = ("tasks", "workflow", "module") if kind == "task" else (kind,)
    for family in kinds:
        folder = root / ".runtime" / family / subject_id
        filename = ("v_" if family == "tasks" else "") + quote(version, safe="") + ".json" if version is not None else None
        candidates = [folder / filename] if filename else list(folder.glob("*.json"))
        documents = [read_json(ordinary_path(path, root=root)) for path in candidates if path.is_file()]
        if documents:
            return max(documents, key=lambda item: item["registration_order"])
    raise FileNotFoundError("definition was not found")


def task_from_document(document):
    """Validate a new definition or native envelope, including any declared source digest."""
    if not isinstance(document, dict):
        raise ValueError("task definition must be an object")
    if "definition" not in document:
        return TaskDefinition.from_dict(document)
    if document.get("schema_version") != "runtime_task_definition_v1":
        raise ValueError("unsupported task definition envelope schema_version")
    if set(document) - {"schema_version", "definition", "definition_sha256", "registration_order"}:
        raise ValueError("unknown task definition envelope field")
    if not isinstance(document["definition"], dict):
        raise ValueError("envelope definition must be an object")
    if "registration_order" in document and (type(document["registration_order"]) is not int or document["registration_order"] < 1):
        raise ValueError("invalid source registration_order")
    task = TaskDefinition.from_dict(document["definition"])
    if "definition_sha256" in document:
        declared = document["definition_sha256"]
        if not isinstance(declared, str) or not re.fullmatch(r"[0-9a-f]{64}", declared) or declared != task.sha256:
            raise ValueError("declared definition digest does not match the source definition")
    return task


def task_from_source(source: Path, *, version: str, preset=None, task_id=None, mcp_connections=None):
    """Construct and validate a ``TaskDefinition`` from a ``module_registration.json`` (v2/v3/v4) or saved definition JSON."""
    return _task_from_source(source, version=version, preset=preset, task_id=task_id, mcp_connections=mcp_connections,
                             default_preset="file_review")


def _task_from_source(source, *, version, preset, task_id, mcp_connections, default_preset):
    source = Path(source).resolve(strict=True)
    registration = source / "module_registration.json" if source.is_dir() else source
    document = read_json(ordinary_path(registration))
    if document.get("schema_version") == "runtime_task_definition_v1":
        task = task_from_document(document)
        for key, value in (("preset", preset), ("task_id", task_id), ("mcp_connections", mcp_connections)):
            if value is not None:
                if key == "mcp_connections":
                    if not isinstance(value, (list, tuple)):
                        raise ValueError("mcp_connections must be a sequence")
                    value = tuple(value)
                if value != getattr(task, key):
                    raise ValueError(f"explicit {key} conflicts with native task definition")
        return TaskDefinition.from_dict({**task.as_dict(), "version": version})
    if document.get("schema_version") not in {"runtime_module_registration_v2", "runtime_module_registration_v3", "runtime_module_registration_v4"}:
        raise ValueError("unsupported task source format")
    folder = registration.parent
    def read(relative):
        return ordinary_path(folder / relative, root=folder).read_text(encoding="utf-8-sig")
    if mcp_connections is not None and not isinstance(mcp_connections, (list, tuple)):
        raise ValueError("mcp_connections must be a sequence")
    task = TaskDefinition(document["module_id"] if task_id is None else task_id, version, read("prompt.md"),
                          json.loads(read(document["input_schema_path"])), json.loads(read(document["output_schema_path"])),
                          default_preset if preset is None else preset, tuple(mcp_connections or ()),
                          metadata={"module_id": document["module_id"], "skill_id": document["skill_id"]})
    task.validate()
    return task
