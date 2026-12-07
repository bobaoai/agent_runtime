"""Shared call-input validation and explicit environment selection; no Provider calls."""
from __future__ import annotations
from collections.abc import Mapping
import os
from pathlib import Path, PurePosixPath
import re
import sys
from uuid import uuid4

from .definitions import TaskDefinition, digest, json_bytes, ordinary_path, read_json, safe_name
from .deliverables import normalize_context, normalize_deliverables
from .foundation.foundation_environment_setup import load_runtime_config, setup_runtime
from .invocation.invocation_host_platform_selection import HOST_PLATFORM, environment_value, merge_environment
from .invocation.invocation_workspace_preparation import validate_project_directory
from .invocation.invocation_schema_projection import task_plane_output_schema, claude_native_output_schema, codex_native_output_schema
from .providers import TRANSPORTS, ENVIRONMENT_KEYS, validate_provider_request, validate_codex_mcp_connections, validate_claude_config_directory

CALL_CHECK_SCHEMA = "runtime_call_check_v1"
RESERVED_ENVIRONMENT = frozenset({"PATH", "TEMP", "TMP", "TMPDIR", "CLAUDE_CODE_TMPDIR", "PYTHONDONTWRITEBYTECODE",
    "HOME", "USER", "LOGNAME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "CODEX_HOME", "CODEX_CA_CERTIFICATE",
    "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"})


class CallValidationError(ValueError):
    """A caller-visible field error, without echoing environment values or whole input objects."""
    def __init__(self, field, code, message):
        super().__init__(message)
        self.field, self.code = field, code

    def as_dict(self):
        return {"field": self.field, "code": self.code, "message": str(self)}


def invalid(field, code, message):
    raise CallValidationError(field, code, message)


def checked(field, code, operation, *, message=None):
    try:
        return operation()
    except CallValidationError:
        raise
    except (ValueError, TypeError, OSError) as exc:
        raise CallValidationError(getattr(exc, "field", field), code, message or str(exc)) from None


def check_result(error=None, environment_selection=()):
    return {"schema_version": CALL_CHECK_SCHEMA, "valid": error is None,
            "errors": [] if error is None else [error.as_dict()],
            "environment_selection": list(environment_selection) if error is None else []}


def _environment_name(name):
    if type(name) is not str or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", name):
        invalid("/agent_environment", "invalid_value", "Environment names must be nonempty ASCII identifiers")
    return name.upper() if os.name == "nt" else name


def _reserved(config, extra=()):
    return RESERVED_ENVIRONMENT | {entry["database_url_env"].upper() for entry in config["release_stores"].values()} | {name.upper() for name in extra}


def select_cli_environment(names, *, source=None, extra_reserved=()):
    """Resolve explicit CLI names to one call-local mapping; never change os.environ."""
    source = os.environ if source is None else source
    result = {}
    for item in names:
        name = _environment_name(item)
        if name in result:
            invalid("/agent_environment/" + name, "duplicate_environment", "Duplicate environment selection")
        if name.upper() in RESERVED_ENVIRONMENT | {key.upper() for key in extra_reserved}:
            invalid("/agent_environment/" + name, "reserved_environment", "Environment name is reserved by Runtime")
        value = environment_value(source, name)
        if value is None:
            invalid("/agent_environment/" + name, "missing_environment", "Selected environment variable is missing")
        result[name] = value
    return result


def _agent_environment(values, config):
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        invalid("/agent_environment", "invalid_type", "agent_environment must be a string mapping or None")
    result = {}
    for key, value in values.items():
        name = _environment_name(key)
        field = "/agent_environment/" + name
        if name in result:
            invalid(field, "duplicate_environment", "Environment names collide on this host")
        if name.upper() in _reserved(config):
            invalid(field, "reserved_environment", "Environment name is reserved by Runtime")
        if type(value) is not str or "\0" in value:
            invalid(field, "invalid_type", "Environment values must be strings without NUL")
        result[name] = value
    return result


def _sequence(value, field, *, paths=False):
    if not isinstance(value, (list, tuple)) or any(not isinstance(v, (str, Path) if paths else str) for v in value):
        invalid(field, "invalid_type", "Expected a list or tuple of paths" if paths else "Expected a list or tuple of strings")
    return tuple(value)


def prepare_inputs(root, task, input_payload, *, transport=None, model=None, effort=None, timeout=None, cli_path=None,
                   project_directory=None, native_project=False, codex_execution_mode=None, command_permits=(),
                   material_root=None, materials=(), read_only_dependencies=(), request_id=None, deliverables=(),
                   context_refs=None, max_deliverable_bytes=64 * 1024 * 1024,
                   max_deliverable_total_bytes=256 * 1024 * 1024, agent_environment=None):
    """Validate caller inputs without writing files; startup resources are resolved separately."""
    from jsonschema import Draft202012Validator, ValidationError, SchemaError
    if not isinstance(root, (str, Path)) or not str(root).strip():
        invalid("/root", "invalid_type", "root must be a nonempty path")
    root = Path(root).resolve()
    if not isinstance(task, TaskDefinition):
        invalid("/task", "invalid_type", "task must be a TaskDefinition")
    try:
        task = checked("/task", "invalid_schema", lambda: TaskDefinition.from_dict(task.as_dict()), message="Invalid task definition")
    except SchemaError:
        invalid("/task", "invalid_schema", "Invalid task schema")
    if not isinstance(input_payload, dict):
        invalid("/input_payload", "invalid_type", "input_payload must be a JSON object")
    try:
        Draft202012Validator(task.input_schema).validate(input_payload)
    except ValidationError as exc:
        field = "/input_payload" + "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in exc.absolute_path)
        invalid(field, "invalid_schema", "Input does not satisfy the task input_schema")
    input_bytes = checked("/input_payload", "invalid_value", lambda: json_bytes(input_payload), message="Input must be finite JSON")
    for key, value in (("model", model), ("effort", effort)):
        if value is not None and (type(value) is not str or not value.strip()):
            invalid("/" + key, "invalid_type", key + " must be a nonempty string")
    if timeout is not None and (type(timeout) is not int or not 1 <= timeout <= 86400):
        invalid("/timeout", "invalid_value", "timeout must be an integer between 1 and 86400")
    if transport is not None and (type(transport) is not str or transport not in TRANSPORTS):
        invalid("/transport", "invalid_value", "Unsupported transport")
    sources = {}
    options = checked("/execution_parameters", "invalid_value", lambda: execution_options(root, task.task_id,
        transport=transport, model=model, effort=effort, timeout=timeout, _sources=sources))
    transport = options["transport_kind"]
    if type(native_project) is not bool:
        invalid("/native_project", "invalid_type", "native_project must be a boolean")
    if codex_execution_mode is not None and type(codex_execution_mode) is not str:
        invalid("/codex_execution_mode", "invalid_type", "codex_execution_mode must be a string or None")
    if codex_execution_mode is not None and (transport != "codex_cli" or codex_execution_mode not in {"host", "configured"}):
        invalid("/codex_execution_mode", "unsupported_combination", "Codex execution mode requires codex_cli and host/configured")
    mode = "host" if codex_execution_mode is None else codex_execution_mode
    permits = _sequence(command_permits, "/command_permits")
    dependencies = _sequence(read_only_dependencies, "/read_only_dependencies", paths=True)
    checked("/provider", "unsupported_combination", lambda: validate_provider_request(task, transport=transport,
        native_project=native_project, codex_execution_mode=mode, command_permits=permits, dependencies=dependencies))
    if task.preset in {"code_change", "mcp_data"} and project_directory is None:
        invalid("/project_directory", "missing_resource", "project preset requires project_directory")
    if project_directory is not None and task.preset not in {"code_change", "mcp_data"}:
        invalid("/project_directory", "unsupported_combination", "this preset does not accept project_directory")
    if native_project and (material_root is not None or dependencies):
        invalid("/material_root", "unsupported_combination", "native project uses project resources, not a material package")
    if materials is not None:
        materials = _sequence(materials, "/materials")
    if material_root is None and (materials is None or materials):
        invalid("/material_root", "missing_resource", "selected material files require material_root")
    if task.preset == "structured_output" and (material_root is not None or dependencies or permits):
        invalid("/material_root", "unsupported_combination", "tool-free task does not accept file or command resources")
    if material_root is not None and (not isinstance(material_root, (str, Path)) or not str(material_root).strip()):
        invalid("/material_root", "invalid_type", "material_root must be a nonempty directory path")
    if material_root is not None and not Path(material_root).is_dir():
        invalid("/material_root", "missing_resource", "material_root must be an existing directory")
    material_rows = checked("/materials", "invalid_value", lambda: _materials(material_root, materials))
    config = checked("/config", "invalid_value", lambda: load_runtime_config(root))
    workspace_root = Path(config["attempt_workspace_root"])
    project = None
    if project_directory is not None:
        if not isinstance(project_directory, (str, Path)) or not str(project_directory).strip():
            invalid("/project_directory", "invalid_type", "project_directory must be a nonempty path")
        project = checked("/project_directory", "invalid_value", lambda: validate_project_directory(Path(project_directory), workspace_root=workspace_root))
    resolved_dependencies = []
    for i, path in enumerate(dependencies):
        if not str(path).strip():
            invalid(f"/read_only_dependencies/{i}", "invalid_value", "Dependency path must be nonempty")
        dependency = checked(f"/read_only_dependencies/{i}", "missing_resource", lambda: ordinary_path(Path(path)))
        if not dependency.is_dir() or dependency == Path(dependency.anchor) or workspace_root.is_relative_to(dependency) or dependency.is_relative_to(workspace_root):
            invalid(f"/read_only_dependencies/{i}", "invalid_value", "read dependency must be a directory outside Runtime-owned storage")
        resolved_dependencies.append(dependency)
    declared = checked("/deliverables", "invalid_value", lambda: normalize_deliverables(deliverables))
    if declared and project is None:
        invalid("/deliverables", "missing_resource", "declared deliverables require project_directory")
    for field, value in (("max_deliverable_bytes", max_deliverable_bytes), ("max_deliverable_total_bytes", max_deliverable_total_bytes)):
        if type(value) is not int or value < 1:
            invalid("/" + field, "invalid_value", "deliverable byte limits must be positive integers")
    context = checked("/context_refs", "invalid_value", lambda: normalize_context(context_refs))
    if request_id is not None:
        checked("/request_id", "invalid_value", lambda: safe_name(request_id, "request_id"))
    schema = checked("/task/output_schema", "invalid_schema", lambda: task_plane_output_schema(task.output_schema))
    if transport == "codex_cli" or transport == "claude_cli" and task.output_mode == "native_structured_output":
        projection = codex_native_output_schema if transport == "codex_cli" else claude_native_output_schema
        checked("/task/output_schema", "invalid_schema", lambda: projection(schema))
    if cli_path is not None and (not isinstance(cli_path, (str, Path)) or not str(cli_path).strip()):
        invalid("/cli_path", "invalid_type", "cli_path must be a nonempty native program name/path")
    agent = _agent_environment(agent_environment, config)
    return dict(root=root, task=task, input_bytes=input_bytes, options=options, sources=sources, config=config,
        workspace_root=workspace_root, project=project, material_rows=material_rows, dependencies=tuple(resolved_dependencies),
        declared=declared, context=context, mode=mode, permits=permits, agent_environment=agent, cli_path=cli_path)


def resolve_startup(prepared, *, cwd=None):
    """Resolve selected resources for a fresh invocation; no subprocesses or filesystem writes."""
    p = prepared
    task, config, transport = p["task"], p["config"], p["options"]["transport_kind"]
    connections = config["mcp_servers"].get(transport, {})
    missing = sorted(set(task.mcp_connections) - set(connections))
    if missing:
        invalid("/config/mcp_servers/" + transport + "/" + missing[0], "missing_resource",
                f"MCP connection {missing[0]} is not configured in root/.runtime/config.json")
    connections = {name: connections[name] for name in task.mcp_connections}
    if transport == "codex_cli":
        connections = checked("/config/mcp_servers/codex_cli", "invalid_value", lambda: validate_codex_mcp_connections(connections),
                              message="Invalid Codex MCP fields or environment references")
    elif transport == "claude_cli":
        from .setup import _claude_refusals
        for name, entry in connections.items():
            refused, referenced = _claude_refusals(entry["config"])
            if refused or {_environment_name(name) for name in referenced} - {_environment_name(name) for name in entry["environment_keys"]}:
                invalid("/config/mcp_servers/claude_cli/" + name, "invalid_value", "Claude MCP fields or environment references are invalid")
    host = dict(os.environ)
    selected = dict(p["agent_environment"])
    rows = {name: {"name": name, "source": "call", "selected_by": ["agent"]} for name in selected}
    for connection, entry in connections.items():
        for key in entry["environment_keys"]:
            name = _environment_name(key)
            field = "/agent_environment/" + name
            if name.upper() in _reserved(config):
                invalid(field, "reserved_environment", "MCP environment selection uses a Runtime-reserved name")
            inherited = environment_value(host, name)
            if name in selected:
                if inherited is not None and inherited != selected[name]:
                    invalid(field, "environment_conflict", "Explicit and MCP environment sources disagree")
            elif inherited is None:
                invalid(field, "missing_environment", "Required MCP environment variable is missing")
            else:
                selected[name] = inherited
                rows[name] = {"name": name, "source": "runtime_process_environment", "selected_by": []}
            rows[name]["selected_by"].append("mcp:" + connection)
    for row in rows.values():
        row["selected_by"] = sorted(set(row["selected_by"]))
    allowed = ENVIRONMENT_KEYS | ({"CODEX_HOME", "CODEX_CA_CERTIFICATE"} if transport == "codex_cli" else set())
    if transport == "claude_cli":
        checked("/config/CLAUDE_CONFIG_DIR", "invalid_value", lambda: validate_claude_config_directory(host))
        allowed |= {"CLAUDE_CONFIG_DIR"}
    environment = merge_environment(HOST_PLATFORM.provider_environment(host, allowed), selected)
    if transport == "codex_cli":
        home = environment_value(environment, "CODEX_HOME")
        if home is not None and not home.strip():
            invalid("/config/CODEX_HOME", "invalid_value", "Explicit CODEX_HOME is empty")
        environment = merge_environment(environment, {"CODEX_HOME": home if home is not None else str(Path.home() / ".codex")})
    parts = [part for part in (environment_value(environment, "PATH") or "").split(os.pathsep) if part.strip().strip('"')]
    environment = merge_environment(environment, {"PATH": os.pathsep.join([str(Path(sys.executable).parent), *parts]), "PYTHONDONTWRITEBYTECODE": "1"})
    program = p["cli_path"] if p["cli_path"] is not None else config["provider_cli_paths"].get(transport)
    if program is None:
        program = HOST_PLATFORM.resolve_cli_program(TRANSPORTS[transport], environment)
        if program is None and transport == "antigravity_cli":
            candidate = Path(host.get("LOCALAPPDATA", "")) / "agy/bin/agy.exe"
            program = str(candidate) if candidate.is_file() else None
    if not program:
        invalid("/cli_path", "missing_resource", "Selected native CLI was not found")
    # A prospective path allocates no workspace. Relative programs still obey the execution cwd rule.
    cwd = cwd or p["project"] or p["workspace_root"] / ("attempt_" + uuid4().hex) / "scratch"
    if os.name == "nt":
        from .invocation.invocation_windows_host_operation import native_program
        resolved = checked("/cli_path", "missing_resource", lambda: native_program([str(program)], cwd=cwd, environment=environment))
    else:
        candidate = Path(program) if os.path.isabs(program) else Path(cwd) / program if os.path.dirname(program) else None
        resolved = str(candidate.resolve()) if candidate and candidate.is_file() else HOST_PLATFORM.resolve_cli_program(str(program), environment)
        if not resolved:
            invalid("/cli_path", "missing_resource", "Selected native CLI was not found")
    checked("/root", "invalid_value", lambda: setup_runtime(p["root"], _check_only=True))
    return dict(connections=connections, environment=environment, environment_selection=[rows[name] for name in sorted(rows)], program=resolved)


def check_task(root, task, input_payload, *, transport=None, model=None, effort=None, timeout=None, cli_path=None,
               project_directory=None, native_project=False, codex_execution_mode=None, command_permits=(),
               material_root=None, materials=(), read_only_dependencies=(), request_id=None, deliverables=(), context_refs=None,
               max_deliverable_bytes=64 * 1024 * 1024, max_deliverable_total_bytes=256 * 1024 * 1024, agent_environment=None):
    """Check the same inputs as run_task without a Provider call or Runtime filesystem writes.

    The caller loads selections through load_selection first. This static result
    does not prove login, model availability, MCP authorization or future resources.
    Expected validation failures return valid=False with field/code/message; an
    unexpected internal exception propagates. Environment values are never returned.
    """
    try:
        prepared = prepare_inputs(root, task, input_payload, transport=transport, model=model, effort=effort, timeout=timeout,
            cli_path=cli_path, project_directory=project_directory, native_project=native_project,
            codex_execution_mode=codex_execution_mode, command_permits=command_permits, material_root=material_root,
            materials=materials, read_only_dependencies=read_only_dependencies, request_id=request_id, deliverables=deliverables,
            context_refs=context_refs, max_deliverable_bytes=max_deliverable_bytes,
            max_deliverable_total_bytes=max_deliverable_total_bytes, agent_environment=agent_environment)
        return check_result(environment_selection=resolve_startup(prepared)["environment_selection"])
    except CallValidationError as exc:
        return check_result(exc)


def execution_options(root, task_id, *, transport=None, model=None, effort=None, timeout=None, _sources=None):
    """Resolve effective transport, model, effort, and timeout for one task invocation.

    Precedence (highest to lowest): explicit arguments,
    ``root/.runtime/execution_parameters/workflows/<task_id>.json``,
    ``root/.runtime/execution_parameters/workspace.json``, and compatibility
    defaults (``claude_cli`` defaults to ``claude-opus-5[1m]`` / ``xhigh``;
    ``codex_cli`` and ``antigravity_cli`` require explicit model and effort;
    timeout defaults to 1200 seconds and must lie in ``1..86400``).
    """
    layers = []
    origins = []
    base = Path(root) / ".runtime" / "execution_parameters"
    for path in (base / "workspace.json", base / "workflows" / (safe_name(task_id) + ".json")):
        if path.exists():
            doc = read_json(ordinary_path(path))
            if doc.get("schema_version") not in {"runtime_execution_parameters_v1", "runtime_execution_parameters_v2"}:
                raise ValueError("unsupported execution parameter format")
            if set(doc) - {"schema_version", "transport_kind", "model_id", "reasoning_profile", "run_timeout_seconds"}:
                raise ValueError("unknown execution parameter")
            layers.append({key: value for key, value in doc.items() if key != "schema_version"})
            origins.append({"layer": "workspace" if path.parent == base else "workflow", "file": str(path)})
    layers.append({key: value for key, value in {"transport_kind": transport, "model_id": model,
                  "reasoning_profile": effort, "run_timeout_seconds": timeout}.items() if value is not None})
    origins.append({"layer": "call", "file": None})
    selected = next((layer["transport_kind"] for layer in reversed(layers) if "transport_kind" in layer), "claude_cli")
    values = {}
    for key in ("model_id", "reasoning_profile", "run_timeout_seconds"):
        for layer in reversed(layers):
            if key in layer:
                if key != "run_timeout_seconds" and layer.get("transport_kind", selected) != selected:
                    raise ValueError(f"{key} belongs to a different configured transport")
                values[key] = layer[key]
                break
    if selected not in TRANSPORTS:
        raise ValueError("unsupported transport")
    values["transport_kind"] = selected
    if selected == "claude_cli":
        values.setdefault("model_id", "claude-opus-5[1m]")
        values.setdefault("reasoning_profile", "xhigh")
    if not values.get("model_id") or not values.get("reasoning_profile"):
        raise ValueError("selected CLI requires explicit model and effort")
    if any(type(values[key]) is not str or not values[key].strip() for key in ("model_id", "reasoning_profile")):
        raise ValueError("model and effort must be non-empty strings")
    values.setdefault("run_timeout_seconds", 1200)
    if type(values["run_timeout_seconds"]) is not int or not 1 <= values["run_timeout_seconds"] <= 86400:
        raise ValueError("timeout must be an integer between 1 and 86400 seconds")
    if _sources is not None:
        for key in values:
            _sources[key] = next((dict(origin) for layer, origin in reversed(list(zip(layers, origins))) if key in layer),
                                 {"layer": "default", "file": None})
    return values


def _materials(root, selected):
    if root is None:
        if selected:
            raise ValueError("selected material files require material_root")
        return []
    root = ordinary_path(Path(root))
    paths = list(root.rglob("*")) if selected is None else [root / name for name in selected]
    rows = []
    seen = set()
    for path in paths:
        path = ordinary_path(path, root=root)
        if path.is_dir():
            if selected is not None:
                raise ValueError("explicit material selection must name files, not directories")
            continue
        if not path.is_file():
            raise ValueError("material must be an ordinary file")
        relative = path.relative_to(root).as_posix()
        for part in PurePosixPath(relative).parts:
            if (not part or part in {".", ".."} or part.endswith((".", " "))
                    or any(ord(c) < 32 or c in '<>:"\\|?*' for c in part)
                    or part.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}):
                raise ValueError("material path is not a portable ordinary filename")
        if relative.casefold() in seen:
            raise ValueError("duplicate or case-colliding material paths")
        seen.add(relative.casefold())
        body = path.read_bytes()
        rows.append((tuple(relative.split("/")), body, False))
    return rows
