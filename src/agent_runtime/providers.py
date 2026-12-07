"""Native CLI arguments and public response formats; no Runtime authorization objects."""
from __future__ import annotations
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import sys

from .definitions import digest, json_bytes
from .foundation.foundation_json_encoding import decode_cli_event
from .invocation.invocation_schema_projection import claude_native_output_schema, codex_native_output_schema, task_plane_output_schema
from .invocation.invocation_host_platform_selection import HOST_PLATFORM, environment_value, merge_environment

TRANSPORTS = {"claude_cli": "claude", "codex_cli": "codex", "antigravity_cli": "agy"}
ENVIRONMENT_KEYS = frozenset({"HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "CLAUDE_CODE_GIT_BASH_PATH"})
PROVIDER_ENVIRONMENT_KEYS = {
    "claude_cli": ENVIRONMENT_KEYS | {"CLAUDE_CONFIG_DIR"},
    "codex_cli": ENVIRONMENT_KEYS | {"CODEX_HOME", "CODEX_CA_CERTIFICATE"},
    "antigravity_cli": ENVIRONMENT_KEYS,
}


def provider_capabilities():
    """Runtime-supported combinations, also consumed by preflight; no native permission translation."""
    return {
        "claude_cli": {"presets": ["structured_output", "file_review", "code_change", "mcp_data"],
            "native_project_presets": ["code_change", "mcp_data"], "output_modes": ["native_structured_output", "prompt_only_json"],
            "command_permit_syntax": "Claude Bash rule, e.g. python *", "sandbox_default": False},
        "codex_cli": {"presets": ["structured_output", "file_review", "code_change", "mcp_data"],
            "native_project_presets": ["code_change", "mcp_data"], "output_modes": ["native_structured_output"],
            "command_permit_syntax": None, "sandbox_default": False},
        "antigravity_cli": {"presets": ["structured_output", "file_review", "code_change"],
            "native_project_presets": ["code_change"], "output_modes": ["native_structured_output"],
            "command_permit_syntax": "Antigravity native rule, e.g. regex:^python script\\.py$", "sandbox_default": False,
            "limitations": ["code_change requires native_project", "MCP selection is not supported"]}}


class ProviderRequestError(ValueError):
    """A native compatibility rejection with the responsible public input field."""
    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


def provider_environment(transport, source):
    """One filtered host environment for setup probes and fresh execution preparation.

    Runtime adds only explicitly selected business/MCP values and its private
    temporary-directory bindings for execution after this shared base is built.
    """
    account = {"claude_cli": "CLAUDE_CONFIG_DIR", "codex_cli": "CODEX_HOME"}.get(transport)
    directory = environment_value(source, account) if account else None
    if directory is not None and (not directory.strip() or not Path(directory).is_absolute()):
        raise ProviderRequestError("/config/" + account, account + " must be an absolute nonempty directory path")
    environment = HOST_PLATFORM.provider_environment(source, PROVIDER_ENVIRONMENT_KEYS[transport])
    if transport == "codex_cli" and directory is None:
        environment = merge_environment(environment, {"CODEX_HOME": str(Path.home() / ".codex")})
    parts = [part for part in (environment_value(environment, "PATH") or "").split(os.pathsep) if part.strip().strip('"')]
    return merge_environment(environment, {"PATH": os.pathsep.join([str(Path(sys.executable).parent), *parts]), "PYTHONDONTWRITEBYTECODE": "1"})


def validate_provider_request(task, *, transport, native_project=False, codex_execution_mode="host",
                              command_permits=(), dependencies=()):
    capabilities = provider_capabilities().get(transport)
    if capabilities is None:
        raise ProviderRequestError("/transport", "unsupported transport")
    if task.preset not in capabilities["presets"]:
        raise ProviderRequestError("/task/preset", f"{transport} does not support preset {task.preset}; see agent-runtime-inspect --providers")
    if task.output_mode not in capabilities["output_modes"]:
        raise ProviderRequestError("/task/output_mode", f"{transport} requires native_structured_output")
    if native_project and (task.preset not in capabilities["native_project_presets"] or dependencies
                           or (command_permits and transport != "antigravity_cli")):
        raise ProviderRequestError("/native_project", "native project requires a supported project preset without extra dependencies; only Antigravity accepts native project command permits")
    if transport == "antigravity_cli" and task.preset == "code_change" and not native_project:
        raise ProviderRequestError("/native_project", "Antigravity code_change requires native_project")
    if command_permits and (task.preset == "structured_output" or capabilities["command_permit_syntax"] is None):
        raise ProviderRequestError("/command_permits", "this provider/preset does not support per-call command permits")
    for index, permit in enumerate(command_permits):
        if not isinstance(permit, str) or not permit.strip() or re.search(r"[\r\n\x00]", permit) or (transport == "claude_cli" and ")" in permit):
            raise ProviderRequestError(f"/command_permits/{index}", f"invalid {transport} command permit")
    if codex_execution_mode not in {"configured", "host"}:
        raise ProviderRequestError("/codex_execution_mode", "invalid Codex execution mode")
    if transport == "codex_cli" and native_project and codex_execution_mode != "host":
        raise ProviderRequestError("/codex_execution_mode", "Codex native project requires host execution mode")


@dataclass
class PreparedCall:
    argv: list[str]
    stdin: str
    configuration: dict


def _toml(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (int, float)):
        return json.dumps(value, allow_nan=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_toml(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(_toml(str(key)) + "=" + _toml(item) for key, item in value.items()) + "}"
    raise ValueError("unsupported Codex configuration value")


def configuration_for_call(task, *, transport, program, model, effort, cwd, materials, temporary,
                           native_project=False, codex_execution_mode="host", command_permits=(),
                           connections=None, dependencies=(), disabled_mcp=()):
    """Map resolved requests to native controls, without rendering argv or writing files.

    Runtime freezes this expected configuration separately from the final assembly.
    It is an explicit policy projection, not an observation of a CLI's effective policy.
    """
    connections = connections or {}
    tools = task.preset != "structured_output"
    validate_provider_request(task, transport=transport, native_project=native_project,
        codex_execution_mode=codex_execution_mode, command_permits=command_permits, dependencies=dependencies)
    write_roots = [str(cwd)] if tools else []
    reads = [str(materials), *map(str, dependencies)] if tools else []
    config = {"transport": transport, "model": model, "effort": effort, "preset": task.preset,
              "cli_program": str(program), "output_mode": task.output_mode,
              "native_project": native_project, "working_directory": str(cwd), "read_directories": reads,
              "write_directories": write_roots, "mcp_connections": list(connections),
              "mcp_connection_sha256": {name: digest(json_bytes(item["config"])) for name, item in connections.items()},
              "sandbox_enabled": transport == "codex_cli" and codex_execution_mode == "configured",
              "filesystem_scope": "task_directed" if native_project or (transport == "codex_cli" and codex_execution_mode == "host") else "provider_configured"}
    if transport == "claude_cli":
        native_tools = ["Read", "Grep", "Glob", "Edit", "Write"] if tools else []
        if tools and (native_project or command_permits):
            native_tools.append("Bash")
        if native_project:
            native_tools += ["PowerShell", "Skill"]
        if connections:
            native_tools += ["ListMcpResourcesTool", "ReadMcpResourceTool", "ToolSearch"]
        allowed = list(native_tools) if native_project else [name for name in native_tools if name in {"Read", "Grep", "Glob", "ListMcpResourcesTool", "ReadMcpResourceTool", "ToolSearch"}]
        if tools:
            allowed.append("Edit(./**)")
        for permit in command_permits:
            allowed.append(f"Bash({permit})")
        allowed += ["mcp__" + name for name in connections]
        settings = {"autoMemoryEnabled": False, "disableAllHooks": True, "sandbox": {"enabled": False}}
        if not native_project:
            settings.update(claudeMdExcludes=["**"], enabledPlugins={})
            if tools:
                settings["permissions"] = {"blockReadsOutsideWorkingDirectories": True,
                    "blockWritesOutsideWorkingDirectories": True, "additionalDirectories": reads}
        config.update(permission_mode="dontAsk", allowed_tools=allowed,
            cli_flags=["-p", *([] if connections or native_project else ["--safe-mode"]),
                *([] if native_project else ["--disable-slash-commands"]), "--strict-mcp-config",
                "--no-chrome", "--no-session-persistence", "--verbose"])
        config.update(settings=settings, tools=native_tools, command_permits=list(command_permits))
        return config
    if transport == "codex_cli":
        settings = {"model_reasoning_effort": effort, "approval_policy": "never", "web_search": "disabled",
                    "agents.enabled": False, "features.shell_tool": tools, "allow_login_shell": False,
                    "features.code_mode.excluded_tool_namespaces": [*(["functions"] if not tools else []), "collaboration", "clock"]}
        settings.update({"features." + name: False for name in ("multi_agent", "plugins", "plugin_sharing", "apps",
            "browser_use", "computer_use", "skill_search", "tool_suggest", "memories", "view_image", "image_generation", "hooks", "workspace_dependencies")})
        if not native_project:
            settings.update({"project_doc_max_bytes": 0, "skills.include_instructions": False, "features.skip_host_skill_discovery": True})
        for name in disabled_mcp:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
                raise ValueError("host MCP name cannot be addressed safely")
        for name, item in connections.items():
            entry = dict(item["config"])
            if set(entry) & {"env", "http_headers", "bearer_token"}:
                raise ValueError("Codex MCP secrets must use environment references")
            entry["enabled"] = True
            config["mcp_connection_sha256"][name] = digest(json_bytes(entry))
        sandbox = ["-s", "danger-full-access"] if codex_execution_mode == "host" else ["-s", "read-only"]
        if tools and codex_execution_mode != "host":
            permissions = {**{path: "read" for path in reads}, **{path: "write" for path in [*write_roots, str(temporary)]}}
            profile = {"default_permissions": "agent_runtime", "permissions.agent_runtime.extends": ":read-only",
                       "permissions.agent_runtime.filesystem": permissions}
            settings.update(profile)
            sandbox = []
        config.update(settings=settings, shell_tool=settings["features.shell_tool"],
            sandbox_mode=sandbox[1] if sandbox else None,
            cli_flags=["--skip-git-repo-check", "--strict-config", "--ephemeral", "--json"])
        config["disabled_host_mcp"] = list(disabled_mcp)
        return config
    if transport != "antigravity_cli":
        raise ValueError("unsupported transport")
    if connections:
        raise ValueError("Antigravity MCP is not supported")
    commands_enabled = tools and bool(command_permits)
    folder = cwd / ".agents" / "agents"
    deny = ["mcp(*)", "read_url(*)", "execute_url(*)"]
    # Native tool frontmatter alone does not suppress command exposure in agy.
    if not commands_enabled:
        deny.append("command(*)")
    if tools:
        permissions = {"allow": [*(f"read_file({Path(p).as_posix()})" for p in [str(cwd), *reads]),
                                  *(f"command({permit})" for permit in command_permits)],
                       "deny": [f"write_file({materials.as_posix()})", f"write_file({folder.parent.as_posix()})", *deny]}
    else:
        permissions = {"deny": ["read_file(*)", "write_file(*)", *deny]}
    settings = {"enableTerminalSandbox": False, "toolPermission": "request-review", "artifactReviewPolicy": "always-proceed",
                "agentMode": "accept-edits" if tools else "", "permissions": permissions}
    config.update(settings=settings, command_permits=list(command_permits),
                  agent=None if native_project else "agent-runtime-task",
                  cli_flags=[] if native_project else ["--disable-slash-commands"])
    return config


def agent_definition(configuration):
    """The generated AGY agent document; native projects keep their own discovery."""
    tools = configuration["preset"] != "structured_output"
    commands = tools and bool(configuration["command_permits"])
    names = ["view_file", "write_to_file", "replace_file_content", "finish"] if tools else ["finish"]
    if commands:
        names += ["run_command", "command_status"]
    return "\n".join([
        "---", "name: agent-runtime-task", "description: Execute the selected Runtime task.", "mainAgent: true", "subagent: false",
        "tools:", *("  - " + tool for tool in names), "mcpServers: []", "skills: []", "plugins: []",
        'commandExecutionPolicy: "auto"' if commands else 'commandExecutionPolicy: "off"', "---",
        "Complete the supplied task and return its result through native structured output.",
        "No command execution is permitted. Use native file read/write tools directly; do not run shell commands."
        if tools and not commands else "", ""])


def prepare_call(task, *, transport, program, model, effort, cwd, materials, temporary, control,
                 prompt, native_project=False, codex_execution_mode="host", command_permits=(),
                 connections=None, dependencies=(), disabled_mcp=()):
    """Render native CLI arguments/files; final launch evidence is parsed separately."""
    connections = connections or {}
    config = configuration_for_call(task, transport=transport, program=program, model=model, effort=effort,
        cwd=cwd, materials=materials, temporary=temporary, native_project=native_project,
        codex_execution_mode=codex_execution_mode, command_permits=command_permits, connections=connections,
        dependencies=dependencies, disabled_mcp=disabled_mcp)
    schema = task_plane_output_schema(task.output_schema)
    if transport == "claude_cli":
        mcp = control / "mcp.json"
        mcp.write_bytes(json_bytes({"mcpServers": {name: item["config"] for name, item in connections.items()}}))
        argv = [str(program), *config["cli_flags"], "--mcp-config", str(mcp), "--model", model, "--effort", effort,
            "--permission-mode", config["permission_mode"], "--output-format", "stream-json",
            "--tools", ",".join(config["tools"]), "--allowedTools", *(config["allowed_tools"] or [""]),
            "--settings", json_bytes(config["settings"]).decode()]
        if task.output_mode == "native_structured_output":
            argv += ["--json-schema", json_bytes(claude_native_output_schema(schema)).decode()]
        for directory in config["read_directories"]:
            argv += ["--add-dir", directory]
        return PreparedCall(argv, prompt, config)
    schema_path = control / "schema.json"
    schema_path.write_bytes(json_bytes(codex_native_output_schema(schema) if transport == "codex_cli" else schema))
    if transport == "codex_cli":
        argv = [str(program), "exec", "-m", model]
        for name, value in config["settings"].items():
            argv += ["-c", name + "=" + _toml(value)]
        for name in disabled_mcp:
            argv += ["-c", f"mcp_servers.{name}.enabled=false"]
        for name, item in connections.items():
            argv += ["-c", f"mcp_servers.{name}=" + _toml({**item["config"], "enabled": True})]
        sandbox = ["-s", config["sandbox_mode"]] if config["sandbox_mode"] is not None else []
        return PreparedCall([*argv, "-C", str(cwd), *sandbox, *config["cli_flags"], "--output-schema", str(schema_path), "-"], prompt, config)
    if config["agent"] is not None:
        agent_path = cwd / ".agents/agents/agent-runtime-task.md"
        agent_path.parent.mkdir(parents=True, exist_ok=True)
        agent_path.write_text(agent_definition(config), encoding="utf-8")
    settings_path = control / "settings.json"
    settings_path.write_bytes(json_bytes(config["settings"]))
    return PreparedCall([str(program), "--input-format", "stream-json", "--output-format", "stream-json",
        "--json-schema", str(schema_path), *([] if config["agent"] is None else ["--agent", config["agent"]]), "--model", model,
        "--effort", effort, "--settings", str(settings_path), *config["cli_flags"]],
        json_bytes({"event": "user", "message": {"content": prompt}}).decode() + "\n", config)


def normalize_usage(transport, raw):
    """Five comparable counters. Missing observations stay None, never guessed zero."""
    if not isinstance(raw, dict):
        raise ValueError("provider usage must be an object")
    def count(key):
        value = raw.get(key)
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"invalid provider usage counter: {key}")
        return value
    total, output = count("input_tokens"), count("output_tokens")
    if transport == "claude_cli":
        ordinary = total
        read, created = count("cache_read_input_tokens"), count("cache_creation_input_tokens")
        total = ordinary + read + created if all(v is not None for v in (ordinary, read, created)) else None
    elif transport == "codex_cli":
        read, created = count("cached_input_tokens"), count("cache_write_input_tokens")
        ordinary = total - read - created if all(v is not None for v in (total, read, created)) else None
    elif transport == "antigravity_cli":
        read, created = count("cache_read_tokens"), None
        ordinary = total - read if total is not None and read is not None else None
        # Observed in AGY 1.5.21: cache_read_tokens can exceed input_tokens.
        # Preserve raw usage in the log; these input counters cannot be normalized.
        if ordinary is not None and ordinary < 0:
            total, read, ordinary = None, None, None
    else:
        raise ValueError("unsupported usage transport")
    if ordinary is not None and ordinary < 0:
        raise ValueError("provider cache counters exceed total input")
    return dict(input_tokens=total, ordinary_input_tokens=ordinary, cache_read_tokens=read,
                cache_creation_tokens=created, output_tokens=output)


def parse_response(transport, raw: bytes, *, model, output_mode, provider_log=None, native_project=False):
    """Parse raw native CLI stdout JSONL into ``(output_dict, normalized_usage, observed_model)``.

    Verifies terminal success events, requested-vs-observed model consistency
    (recording ``model_observation_source`` on ``provider_log``), and native
    ``denied_actions`` diagnostics. Undecodable raw lines never fabricate events.
    """
    events = []
    for line in raw.splitlines():
        try:
            events.append(decode_cli_event(line.decode("utf-8")))
        except (UnicodeError, ValueError):
            continue
    usage = {}
    observed_model = None
    model_source = None
    if transport == "claude_cli":
        initial = [e for e in events if e.get("type") == "system" and e.get("subtype") == "init"]
        final = [e for e in events if e.get("type") == "result"]
        if len(initial) != 1 or len(final) != 1:
            raise ValueError("Claude init or terminal result is missing or duplicated")
        terminal = final[0]
        if terminal.get("subtype") != "success" or terminal.get("is_error") is not False:
            raise ValueError("Claude reported a failed invocation")
        observed_model = initial[0].get("model")
        if not isinstance(observed_model, str) or observed_model.removesuffix("[1m]") != model.removesuffix("[1m]"):
            raise ValueError("Claude model differs from requested model")
        response_models = {e["message"]["model"].removesuffix("[1m]") for e in events if e.get("type") == "assistant"
                           and isinstance(e.get("message"), dict) and isinstance(e["message"].get("model"), str)}
        if response_models and any(value.removesuffix("[1m]") != model.removesuffix("[1m]") for value in response_models):
            raise ValueError("Claude response model differs from requested model")
        observed_model = next(iter(response_models)) if response_models else observed_model.removesuffix("[1m]")
        model_source = "assistant" if response_models else "initialization"
        value = terminal.get("structured_output") if output_mode == "native_structured_output" else json.loads(terminal.get("result", ""))
        usage = terminal.get("usage") or {}
    elif transport == "codex_cli":
        final = [e for e in events if e.get("type") == "turn.completed"]
        messages = [e["item"].get("text") for e in events if e.get("type") == "item.completed"
                    and isinstance(e.get("item"), dict) and e["item"].get("type") == "agent_message"]
        if len(final) != 1 or not messages or any(e.get("type") in {"turn.failed", "error"} for e in events):
            raise ValueError("Codex has no successful terminal turn and result")
        value = json.loads(messages[-1])
        usage = final[0].get("usage") or {}
    else:
        initial = [e.get("init") for e in events if e.get("event") == "init"]
        final = [e.get("result") for e in events if e.get("event") == "result"]
        if len(initial) != 1 or len(final) != 1 or not isinstance(final[0], dict) or not isinstance(initial[0], dict):
            raise ValueError("Antigravity init or terminal result is missing or duplicated")
        if (not native_project and initial[0].get("agent") != "agent-runtime-task") or initial[0].get("model") != model:
            raise ValueError("Antigravity agent or model differs from the requested configuration")
        if provider_log is not None:
            provider_log["observed_agent"] = initial[0].get("agent")
        value = final[0].get("structured_output")
        if not isinstance(value, dict) and final[0].get("denied_actions"):
            raise ValueError("Antigravity returned no structured output after denied_actions: "
                             + json.dumps(final[0]["denied_actions"], ensure_ascii=False))
        if final[0].get("status") != "SUCCESS":
            raise ValueError("Antigravity reported a failed invocation")
        observed_model = initial[0]["model"]
        model_source = "initialization"
        usage = final[0].get("usage") or {}
    if not isinstance(value, dict):
        raise ValueError("CLI did not return the selected structured output object")
    json_bytes(value)
    if provider_log is not None:
        provider_log.update(raw_usage=usage, model_observation_source=model_source)
    normalized = normalize_usage(transport, usage)
    if (provider_log is not None and transport == "antigravity_cli" and usage.get("input_tokens") is not None
            and normalized["input_tokens"] is None):
        provider_log["usage_diagnostics"] = ["cache_read_tokens_exceed_input_tokens; normalized input counters unavailable"]
    return value, normalized, observed_model

def installed_agy_program(environment) -> str | None:
    """The official Windows installer's fixed location of agy.exe, or None.

    Used only after an explicit path, the configured path and PATH found nothing:
    a process started before the installer updated the user PATH keeps the old
    PATH. Only %LOCALAPPDATA%\\agy\\bin\\agy.exe is checked; nothing is searched.
    """
    if os.name != "nt":
        return None
    base = next((value for key, value in environment.items() if key.upper() == "LOCALAPPDATA"), "")
    if not base:
        return None
    candidate = Path(base) / "agy" / "bin" / "agy.exe"
    return os.path.abspath(candidate) if candidate.is_file() else None

CODEX_MCP_FIELDS = frozenset({
    "command", "args", "cwd", "url", "startup_timeout_sec", "tool_timeout_sec", "enabled",
    "enabled_tools", "disabled_tools", "default_tools_approval_mode",
    "env_vars", "bearer_token_env_var", "env_http_headers",
})

CODEX_MCP_LITERAL_CREDENTIAL_FIELDS = frozenset({"env", "http_headers", "bearer_token"})

def validate_codex_mcp_connections(connections) -> dict[str, dict]:
    """Validate host-selected Codex MCP connections; return a private copy.

    Each value is ``{"config": {...}, "environment_keys": [...]}``. The config
    may use only CODEX_MCP_FIELDS; ``env``, ``http_headers`` and
    ``bearer_token`` (literal credential values) and unknown keys are refused,
    naming the field. Every variable referenced by ``env_vars``,
    ``bearer_token_env_var`` or ``env_http_headers`` must be listed in
    ``environment_keys``. Values are never read here; ``args`` and ``url`` are
    not credential channels by contract and are passed as given.
    """
    from .foundation.foundation_environment_setup import validate_mcp_connection_entries
    entries = validate_mcp_connection_entries(connections)
    for name, entry in entries.items():
        config = entry["config"]
        for field in config:
            if field in CODEX_MCP_LITERAL_CREDENTIAL_FIELDS:
                raise ValueError(f"Codex MCP connection {name}: field {field} carries literal credentials; "
                                 "use env_vars, bearer_token_env_var or env_http_headers")
            if field not in CODEX_MCP_FIELDS:
                raise ValueError(f"Codex MCP connection {name}: field {field} is not accepted")
        referenced = []
        if "env_vars" in config:
            if type(config["env_vars"]) is not list or any(type(item) is not str for item in config["env_vars"]):
                raise ValueError(f"Codex MCP connection {name}: env_vars must be a list of variable names")
            referenced.extend(config["env_vars"])
        if "bearer_token_env_var" in config:
            if type(config["bearer_token_env_var"]) is not str:
                raise ValueError(f"Codex MCP connection {name}: bearer_token_env_var must be a variable name")
            referenced.append(config["bearer_token_env_var"])
        if "env_http_headers" in config:
            headers = config["env_http_headers"]
            if type(headers) is not dict or any(type(value) is not str for value in headers.values()):
                raise ValueError(f"Codex MCP connection {name}: env_http_headers must map headers to variable names")
            referenced.extend(headers.values())
        normalize = str.upper if os.name == "nt" else str
        missing = sorted(name for name in set(referenced) if normalize(name) not in {normalize(key) for key in entry["environment_keys"]})
        if missing:
            raise ValueError(f"Codex MCP connection {name}: referenced variables {missing} are not in environment_keys")
    return entries
