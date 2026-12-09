"""Parse and retain Runtime's final explicit CLI input before model execution.

This checks Runtime's rendering, not a provider's inherited policy or actual tool use.
No host config discovery, subprocesses, registry, or additional persistence layer.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import tomllib
from urllib.parse import urlsplit, parse_qsl

from .definitions import digest, json_bytes, ordinary_path
from .providers import _toml, agent_definition
from .invocation.invocation_schema_projection import (
    claude_native_output_schema, codex_native_output_schema, task_plane_output_schema,
)


class LaunchConfigurationMismatch(ValueError):
    """The final explicit CLI input does not implement the resolved request."""


_SINGLE = {
    "claude_cli": {"--model", "--effort", "--permission-mode", "--output-format", "--tools",
                   "--settings", "--mcp-config", "--json-schema"},
    "codex_cli": {"-m", "-C", "-s", "--output-schema"},
    "antigravity_cli": {"--model", "--effort", "--input-format", "--output-format", "--json-schema", "--agent", "--settings"},
}
_FLAGS = {
    "claude_cli": {"-p", "--safe-mode", "--disable-slash-commands", "--strict-mcp-config", "--no-chrome", "--no-session-persistence", "--verbose"},
    "codex_cli": {"--skip-git-repo-check", "--strict-config", "--ephemeral", "--json"},
    "antigravity_cli": {"--disable-slash-commands"},
}
_SECRET_KEYS = {"password", "passwd", "token", "bearer_token", "api_key", "secret", "authorization", "cookie",
                "access_token", "auth_token", "x_api_key"}
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_ENV_REFERENCE = re.compile(r"(?:(?:Bearer|Basic) )?\$\{[A-Za-z_][A-Za-z0-9_]{0,127}\}\Z", re.I)
_REDACTED = "<redacted>"


def launch_expectation(task, configuration, *, control, cwd, prompt, connections, timeout_seconds):
    """Freeze request-derived native requirements before the renderer is called."""
    c = configuration
    transport = c["transport"]
    options = {flag: True for flag in c["cli_flags"]}
    files = {}
    schema = task_plane_output_schema(task.output_schema)
    if transport == "codex_cli":
        overrides = dict(c["settings"])
        overrides.update({f"mcp_servers.{name}.enabled": False for name in c["disabled_host_mcp"]})
        overrides.update({f"mcp_servers.{name}": {**item["config"], "enabled": True} for name, item in connections.items()})
        options.update({"-m": c["model"], "-C": str(cwd), "-c": overrides, "--output-schema": str(control / "schema.json")})
        if c["sandbox_mode"] is not None:
            options["-s"] = c["sandbox_mode"]
        files["schema"] = codex_native_output_schema(schema)
    else:
        options.update({"--model": c["model"], "--effort": c["effort"], "--output-format": "stream-json"})
        if transport == "claude_cli":
            options.update({"--permission-mode": c["permission_mode"], "--tools": ",".join(c["tools"]),
                "--allowedTools": c["allowed_tools"], "--settings": c["settings"], "--mcp-config": str(control / "mcp.json")})
            if c["read_directories"]:
                options["--add-dir"] = c["read_directories"]
            files["mcp"] = {"mcpServers": {name: item["config"] for name, item in connections.items()}}
            if c["output_mode"] == "native_structured_output":
                options["--json-schema"] = claude_native_output_schema(schema)
        else:
            options.update({"--input-format": "stream-json", "--json-schema": str(control / "schema.json"),
                            "--settings": str(control / "settings.json")})
            files.update(schema=schema, settings=c["settings"])
            if c["agent"] is not None:
                options["--agent"] = c["agent"]
                files["agent"] = _agent_document(agent_definition(c))
            prompt = json_bytes({"event": "user", "message": {"content": prompt}}).decode() + "\n"
    return json.loads(json_bytes({"program": c["cli_program"], "cwd": str(cwd), "timeout_seconds": timeout_seconds,
        "positionals": ["exec", "-"] if transport == "codex_cli" else [], "options": options, "files": files,
        "stdin_sha256": digest(prompt.encode("utf-8"))}))


def _json(body):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate key")
            value[key] = item
        return value
    def invalid(value):
        raise ValueError("nonfinite JSON")
    value = json.loads(body, object_pairs_hook=unique, parse_constant=invalid)
    json_bytes(value)  # Also reject overflowing JSON floats.
    return value


def _agent_document(text):
    """Parse only Runtime's generated YAML frontmatter, not arbitrary project YAML."""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        raise ValueError("missing generated agent frontmatter")
    header, separator, instructions = text[4:].partition("\n---\n")
    if not separator:
        raise ValueError("unterminated generated agent frontmatter")
    fields, current = {}, None
    for line in header.splitlines():
        if line.startswith("  - "):
            if current is None or not isinstance(fields[current], list):
                raise ValueError("unexpected generated agent list")
            fields[current].append(line[4:])
            continue
        key, colon, value = line.partition(":")
        if not colon or not re.fullmatch(r"[A-Za-z]+", key) or key in fields:
            raise ValueError("invalid generated agent field")
        value = value.strip()
        fields[key] = ([] if not value else _json(value) if value.startswith(('"', '[')) or value in {"true", "false"} else value)
        current = key
    return {"frontmatter": fields, "instructions": instructions}


def _arguments(argv, transport):
    if not isinstance(argv, list) or not argv or any(type(arg) is not str for arg in argv):
        raise ValueError("invalid argv")
    options, positions, encoded = {}, [], {}
    i = 1
    while i < len(argv):
        key = argv[i]
        i += 1
        if transport == "codex_cli" and key == "-c":
            text = argv[i]
            i += 1
            name, separator, value = text.partition("=")
            if not separator or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise ValueError("invalid native override")
            values = tomllib.loads("value=" + value)
            json_bytes(values)
            if set(values) != {"value"} or name in options.setdefault("-c", {}):
                raise ValueError("duplicate or malformed override")
            options["-c"][name] = values["value"]
            encoded[i - 1] = (name, values["value"])
        elif transport == "claude_cli" and key == "--allowedTools":
            if key in options:
                raise ValueError("duplicate native option")
            values = []
            while i < len(argv) and not argv[i].startswith("-"):
                values.append(argv[i])
                i += 1
            if not values:
                raise ValueError("missing native allow rules")
            options[key] = [] if values == [""] else values
        elif transport == "claude_cli" and key == "--add-dir":
            options.setdefault(key, []).append(argv[i])
            i += 1
        elif key in _SINGLE[transport]:
            if key in options:
                raise ValueError("duplicate native option")
            options[key] = argv[i]
            if transport == "claude_cli" and key in {"--settings", "--json-schema"}:
                options[key] = _json(argv[i])
                encoded[i] = (None, options[key])
            i += 1
        elif key in _FLAGS[transport]:
            if key in options:
                raise ValueError("duplicate native flag")
            options[key] = True
        elif transport == "codex_cli" and key in {"exec", "-"}:
            positions.append(key)
        else:
            raise ValueError("unknown native argument")
    return {"program": argv[0], "positionals": positions, "options": options}, encoded


def _differences(expected, actual, path=""):
    if isinstance(expected, dict) and isinstance(actual, dict):
        rows = []
        for key in sorted(expected.keys() | actual.keys()):
            child = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in actual:
                rows.append({"path": child, "kind": "missing", "expected": expected[key]})
            elif key not in expected:
                rows.append({"path": child, "kind": "unexpected", "actual": actual[key]})
            else:
                rows.extend(_differences(expected[key], actual[key], child))
        return rows
    return [] if json_bytes(expected) == json_bytes(actual) else [{"path": path, "kind": "different", "expected": expected, "actual": actual}]


def _at_path(document, path):
    for key in path.split("/")[1:]:
        if document == _REDACTED:
            return _REDACTED
        document = document[key.replace("~1", "/").replace("~0", "~")]
    return document


def _key(value):
    return value.lower().replace("-", "_")


def _credential_argument(value):
    candidate = value
    if candidate.startswith("-"):
        name, separator, suffix = re.split(r"([=:])", candidate, maxsplit=1) if re.search(r"[=:]", candidate) else (candidate, "", "")
        if separator and _key(name.lstrip("-")) in _SECRET_KEYS:
            return _REDACTED
        if separator:
            candidate = suffix
    if "://" in candidate:
        try:
            url = urlsplit(candidate)
            if url.username is not None or url.password is not None or any(
                    _key(key) in _SECRET_KEYS for key, _ in (*parse_qsl(url.query), *parse_qsl(url.fragment))):
                return _REDACTED
        except ValueError:
            return _REDACTED
    return value


def _safe_mcp(value):
    """Only native MCP credential locations; never scan environment values or public metadata."""
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key == "mcpServers" and isinstance(item, dict):
            result[key] = {name: _safe_mcp(entry) for name, entry in item.items()}
        elif key == "env_http_headers":
            result[key] = {name: text if isinstance(text, str) and _ENV_NAME.fullmatch(text) else _REDACTED
                           for name, text in item.items()} if isinstance(item, dict) else _REDACTED
        elif key == "bearer_token_env_var":
            result[key] = item if isinstance(item, str) and _ENV_NAME.fullmatch(item) else _REDACTED
        elif key == "env_vars":
            result[key] = [text if isinstance(text, str) and _ENV_NAME.fullmatch(text) else _REDACTED
                           for text in item] if isinstance(item, list) else _REDACTED
        elif key in {"env", "headers", "http_headers"}:
            result[key] = {name: text if isinstance(text, str) and _ENV_REFERENCE.fullmatch(text) else _REDACTED
                           for name, text in item.items()} if isinstance(item, dict) else _REDACTED
        elif _key(key) in _SECRET_KEYS:
            result[key] = _REDACTED
        elif key == "args" and isinstance(item, list):
            result[key] = [_REDACTED if i and isinstance(item[i - 1], str) and item[i - 1].startswith("-")
                           and _key(item[i - 1].lstrip("-")) in _SECRET_KEYS else
                           _credential_argument(text) if isinstance(text, str) else text for i, text in enumerate(item)]
        elif isinstance(item, str):
            result[key] = _credential_argument(item)
        else:
            result[key] = item
    return result


def _safe_parsed(parsed, transport):
    saved = json.loads(json_bytes(parsed))
    if transport == "claude_cli" and "mcp" in saved["files"]:
        saved["files"]["mcp"] = _safe_mcp(saved["files"]["mcp"])
    if transport == "codex_cli":
        for key, value in saved["options"].get("-c", {}).items():
            if key.startswith("mcp_servers."):
                saved["options"]["-c"][key] = _safe_mcp(value)
    return saved


def _marks(original, saved, path):
    if json_bytes(original) == json_bytes(saved):
        return []
    if isinstance(original, dict) and isinstance(saved, dict):
        return [row for key in original for row in _marks(original[key], saved[key],
            path + "/" + key.replace("~", "~0").replace("/", "~1"))]
    if isinstance(original, list) and isinstance(saved, list) and len(original) == len(saved):
        return [row for i, (a, b) in enumerate(zip(original, saved)) for row in _marks(a, b, path + f"/{i}")]
    return [{"path": path, "sha256": digest(json_bytes(original))}]


def capture_launch(call, expected, *, transport, control, cwd, timeout_seconds):
    """Read the final argv/files and compare with the separately frozen request.

    Returns a JSON-safe record even on a parse failure. The caller must persist it
    and reject any check other than ``matched`` before handing argv to the runner.
    Raw argv never enters an error message. Inherited/discovered host configuration
    is outside this snapshot, as are environment values and provider-internal state.
    """
    argv = call.argv
    evidence = {"schema_version": "runtime_launch_v1", "transport": transport, "dispatch": "not_called",
                "argv": None, "argv_sha256": digest(json_bytes(argv)) if isinstance(argv, list) and all(type(v) is str for v in argv) else None,
                "files": [], "parsed": None,
                "check": {"status": "invalid", "differences": []}, "redactions": []}
    location = "/argv"

    try:
        parsed, encoded = _arguments(argv, transport)
        parsed.update(cwd=str(cwd), timeout_seconds=timeout_seconds, files={}, stdin_sha256=digest(call.stdin.encode("utf-8")))
        options = parsed["options"]
        references = ({"mcp": (options.get("--mcp-config"), "json")} if transport == "claude_cli" else
            {"schema": (options.get("--output-schema"), "json")} if transport == "codex_cli" else
            {"schema": (options.get("--json-schema"), "json"), "settings": (options.get("--settings"), "json")})
        if transport == "antigravity_cli" and "--agent" in options:
            # Runtime only renders this fixed local agent; never inspect arbitrary project files.
            if options["--agent"] != "agent-runtime-task":
                raise ValueError("unknown generated agent")
            references["agent"] = (str(Path(cwd) / ".agents/agents/agent-runtime-task.md"), "text")
        for role, (path, format_) in references.items():
            if path is None:
                continue
            location = "/files/" + role
            root = Path(cwd) / ".agents/agents" if role == "agent" else control
            with ordinary_path(Path(path), root=root).open("rb") as stream:
                body = stream.read(16 * 1024 * 1024 + 1)
            if len(body) > 16 * 1024 * 1024:
                raise ValueError("control file exceeds snapshot budget")
            content = _json(body) if format_ == "json" else body.decode("utf-8")
            parsed["files"][role] = _agent_document(content) if role == "agent" else content
            sanitized = _safe_mcp(content) if role == "mcp" else content
            evidence["redactions"].extend(_marks(content, sanitized, f'/files/{len(evidence["files"])}/content'))
            evidence["files"].append({"role": role, "path": path, "format": format_, "sha256": digest(body),
                "redacted": sanitized != content,
                "content": body.decode("utf-8") if sanitized == content else
                           json_bytes(sanitized).decode() if format_ == "json" else sanitized})
        differences = _differences(expected, parsed)
        evidence["parsed"] = _safe_parsed(parsed, transport)
        evidence["redactions"].extend(_marks(parsed, evidence["parsed"], "/parsed"))
        safe_expected = _safe_parsed(expected, transport) if differences else None
        # Redact structured arguments before serializing them back to their native syntax.
        saved_argv = list(argv)
        for index, (name, value) in encoded.items():
            sanitized = _safe_mcp(value) if name is not None and name.startswith("mcp_servers.") else value
            if sanitized != value:
                saved_argv[index] = (name + "=" + _toml(sanitized)) if name is not None else json_bytes(sanitized).decode()
                evidence["redactions"].extend(_marks(value, sanitized, f"/argv/{index}"))
        evidence["argv"] = saved_argv
        evidence["check"] = {"status": "mismatch" if differences else "matched", "differences": [
            {**row, **{key: _at_path(document, row["path"]) for key, document in
                      (("expected", safe_expected), ("actual", evidence["parsed"])) if key in row}} for row in differences]}
        evidence["redactions"].extend(_marks(differences, evidence["check"]["differences"], "/check/differences"))
    except (ValueError, TypeError, KeyError, IndexError, OSError) as exc:
        # A malformed value cannot be safely decoded/redacted: retain its digest only.
        evidence.update(argv=None, parsed=None, files=[], redactions=[])
        evidence["check"] = {"status": "invalid", "differences": [{"path": location, "kind": "unreadable_or_invalid",
            "error_type": type(exc).__name__}]}
    return evidence
