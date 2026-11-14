"""Translate normalized Runtime execution requests into isolated Claude CLI calls."""

from __future__ import annotations

from .invocation_host_platform_selection import HOST_PLATFORM, private_temporary_directory

import hashlib
from .invocation_process_execution import invocation_deadline, invocation_budget_expired

from contextlib import ExitStack
import json
import locale
import os
from pathlib import Path
import re
import subprocess
from typing import Callable

from jsonschema import Draft202012Validator, ValidationError

from ..contracts.invocation_adapter_definition import (
    AuthorizedAgentExecutionHost, AuthorizedAgentExecutionRequest, AgentExecutionResult, OutputSubmission,
    SelfTestResourceUnavailableError, AgentExecutionAdapterDescriptor,
)
from ..foundation.foundation_json_encoding import decode_cli_event
from ..registry.registry_release_registration import RuntimeReleaseRegistry
from .invocation_context_preparation import InvocationExecutionExpectation, prepare_registered_invocation_context
from .invocation_process_execution import (
    run_cli_process, CliEventSummary, CliProcessInterrupted, CliProcessProgress, CliProcessStartupError,
    CliProgressChannel, _capture_cli_interrupts, _runtime_python_executable, _runtime_python_read_roots,
)
from .invocation_cli_logging import captured_cli_streams
from .invocation_prompt_assembly import NATIVE_STRUCTURED_OUTPUT
from .invocation_result_assembly import (
    TerminalAdapterFailure, commit_attempt_trace_json, completed_adapter_result,
    raise_terminal_failure, finalize_adapter_result,
)
from .invocation_schema_projection import NativeOutputSchemaProjectionError, claude_native_output_schema
from .invocation_tool_definition import ModuleArtifactHost, runtime_package_version
from .invocation_provider_tool_execution import ProviderToolSessionBridge
from .invocation_local_resource_preparation import (
    parse_local_resources, assert_local_materials_unchanged, LocalResourceError, stage_attempt_materials,
)
from .invocation_local_command_execution import LocalCommandSession, LOCAL_COMMAND_CLI_TOOL_NAME
from .invocation_workspace_preparation import (
    AttemptWorkspaceConflictError, lease_attempt_workspace, prepare_attempt_workspace,
)


NATIVE_TOOLS = {"read": "Read", "search": "Grep", "shell": "Bash"}
_CURRENT_BINDING = ("claude_cli_adapter", "v3")
# The CLI's native structured-output tool; an output mechanism, not a task tool.
_STRUCTURED_OUTPUT_TOOL = "StructuredOutput"
_PENDING_TOOL_LIMIT = 64
_NATIVE_TOOL_CATEGORIES = {name: category for category, name in NATIVE_TOOLS.items()}
_PREFLIGHT_LIMIT_SECONDS = 30


def _run_cli_preflight(argv: list[str], *, environment: dict[str, str], deadline: float | None) -> str:
    """Run one selected-CLI probe in the owned process runner and return its stdout text.

    The probe keeps its argv, filtered environment and the Runtime's current
    directory. Its 30 s limit is combined with the live deadline, which is never
    extended. Output is decoded as text-mode subprocess.run did (locale encoding,
    universal newlines) and a nonzero exit raises CalledProcessError. Like the main
    invocation, its whole process tree is stopped and confirmed; unconfirmed
    cleanup or a start failure raises the process module's structured error, so
    the main Provider process never starts after an uncertain probe.
    """
    result = run_cli_process(argv=argv, prompt="", cwd=Path.cwd(), timeout_seconds=_PREFLIGHT_LIMIT_SECONDS,
                             environment=environment, deadline_monotonic=deadline)
    encoding = locale.getpreferredencoding(False)
    stdout, stderr = (raw.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
                      for raw in (result.stdout_bytes, result.stderr_bytes))
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, argv, output=stdout, stderr=stderr)
    return stdout


class _ClaudeEventProgress:
    """Per-Attempt safe summary of Claude stream-json activity for live display.

    Reads only event and block types, tool_use id and name, and tool_result
    tool_use_id; never content, arguments, text, thinking or token values. A
    bounded map of at most 64 pending requests correlates a result with its
    request's category inside this call; uncorrelated results are unknown.
    Malformed nesting is handled by explicit checks. Any unexpected fault stops
    event summaries through the channel and is never raised to the caller.
    """

    def __init__(self, channel: CliProgressChannel, *, native_structured_output: bool) -> None:
        self._channel = channel
        self._native_structured_output = native_structured_output
        self._callback_tools: frozenset[str] = frozenset()
        self._pending: dict[str, str] = {}
        self._model_active = False
        self._stopped = False

    def bind_callback_tools(self, names) -> None:
        """Accept the frozen callback bridge's CLI tool names before the CLI starts."""
        self._callback_tools = frozenset(name for name in names if isinstance(name, str))

    def record(self, event: dict) -> None:
        """Publish the recognized transition in one decoded event; never raises."""
        if self._stopped:
            return
        try:
            summary = self._summarize(event)
            if summary is not None:
                self._channel.event(summary)
        except Exception:
            self._stop()

    def declared_command(self, command_id: str, finished: bool) -> None:
        """Publish a declared command bound by LocalCommandSession; never raises."""
        if self._stopped:
            return
        try:
            phase = "declared_command_finished" if finished else "declared_command_started"
            self._channel.event(CliEventSummary(phase, "declared_command", command_id))
        except Exception:
            self._stop()

    def _stop(self) -> None:
        self._stopped = True
        self._channel.stop_events()

    def _category(self, name) -> str:
        if not isinstance(name, str):
            return "other_tool"
        if name in _NATIVE_TOOL_CATEGORIES:
            return _NATIVE_TOOL_CATEGORIES[name]
        if name == LOCAL_COMMAND_CLI_TOOL_NAME:
            return "declared_command"
        if name in self._callback_tools:
            return "declared_callback"
        if self._native_structured_output and name == _STRUCTURED_OUTPUT_TOOL:
            return "structured_output"
        return "other_tool"

    def _transition(self, phase: str, category: str | None = None) -> CliEventSummary:
        self._model_active = False
        return CliEventSummary(phase, category)

    def _activity(self) -> CliEventSummary | None:
        if self._model_active:
            return None
        self._model_active = True
        return CliEventSummary("model_activity_observed")

    def _summarize(self, event: dict) -> CliEventSummary | None:
        kind, subtype = event.get("type"), event.get("subtype")
        if kind == "system" and subtype == "init":
            return self._transition("init_observed")
        if kind == "system" and subtype == "thinking_tokens":
            return self._activity()
        if kind == "result":
            return self._transition("final_result_observed")
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        blocks = [block for block in blocks if isinstance(block, dict)] if isinstance(blocks, list) else []
        if kind == "assistant":
            uses = [block for block in blocks if block.get("type") == "tool_use"]
            if not uses:
                return self._activity()
            for use in uses:
                identity = use.get("id")
                if isinstance(identity, str) and identity:
                    if identity not in self._pending and len(self._pending) >= _PENDING_TOOL_LIMIT:
                        del self._pending[next(iter(self._pending))]
                    self._pending[identity] = self._category(use.get("name"))
            return self._transition("tool_requested", self._category(uses[-1].get("name")))
        if kind == "user":
            results = [block for block in blocks if block.get("type") == "tool_result"]
            if results:
                categories = []
                for item in results:
                    identity = item.get("tool_use_id")
                    valid = isinstance(identity, str) and identity
                    categories.append(self._pending.pop(identity, "unknown") if valid else "unknown")
                return self._transition("tool_result_observed", categories[-1])
        return None


def _validate_binding(binding: tuple[str, str]) -> None:
    if type(binding) is not tuple or binding != _CURRENT_BINDING:
        raise ValueError("ClaudeAdapter requires claude_cli_adapter@v3; historical records need an explicit new execution Profile")


def _execution_expectation(profile, adapter_binding=_CURRENT_BINDING) -> InvocationExecutionExpectation:
    """Validate supported field combinations without opening executable/resources."""
    _validate_binding(adapter_binding)
    profile.validate()
    if (profile.executor_adapter_id, profile.executor_adapter_revision) != adapter_binding:
        raise ValueError("Execution Profile targets another ClaudeAdapter binding")
    if profile.transport_kind != "claude_cli" or profile.provider_id != "anthropic":
        raise ValueError("ClaudeAdapter requires the anthropic claude_cli transport")
    if profile.gateway_access_reasons or profile.semantic_input_delivery_mode in {"gateway_read", "hybrid"}:
        raise ValueError("ClaudeAdapter does not support production Gateway access or gateway_read/hybrid input")
    if profile.execution_mode not in {"agent", "tool_free"}:
        raise ValueError("ClaudeAdapter supports agent and tool_free execution")
    if profile.semantic_input_delivery_mode != "inline" or profile.network_policy != "denied":
        raise ValueError("ClaudeAdapter requires inline input and denied tool network")
    if profile.attempt_workspace_policy not in {"none", "own_draft_read_write"}:
        raise ValueError("ClaudeAdapter requests an unsupported workspace policy")
    if profile.reasoning_profile not in {"low", "medium", "high", "xhigh", "max"}:
        raise ValueError("ClaudeAdapter requests an unsupported CLI effort")
    return InvocationExecutionExpectation(
        executor_adapter_id=adapter_binding[0], executor_adapter_revision=adapter_binding[1],
        transport_kind="claude_cli", execution_mode=profile.execution_mode,
        semantic_input_delivery_mode="inline", attempt_workspace_policy=profile.attempt_workspace_policy,
        network_policy="denied", tool_policy=profile.tool_policy,
    )


# Host variables passed through to every Claude CLI process; Runtime sets PATH,
# temporary directories and Git/Python isolation itself.
_ENVIRONMENT_KEYS = frozenset({
    "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR",
})


def _model_identity(value):
    """Accept exact model IDs and the known CLI context-window selector only.

    The response stream reports claude-opus-5 for claude-opus-5[1m]. Do not infer
    a model family from aliases, prefixes, or unrelated auxiliary model usage.
    """
    return value.removesuffix("[1m]") if isinstance(value, str) else None


class ClaudeAdapter:
    """Execute a normalized request through one Claude CLI translation path.

    Agent and tool_free requests independently select an empty tool set or a
    subset of read/search/shell, no model write area or a private draft, and
    prompt_only_json or native_structured_output. Agent mode also supports
    explicitly supplied self-test callbacks through its trusted tool-session
    factory; that local bridge does not provide production Gateway access.
    Frozen permissions are never
    inferred from task text, model choice or old saved Profile records. Unsupported
    combinations, including Gateway requests without a CLI bridge, fail before
    provider invocation. The canonical output schema is always validated.

    Tool events and initialization capability descriptions remain in the raw
    streams. Inspection interprets them on demand; explicit Evaluation judges
    behavior. This adapter validates the final response and actual Runtime
    resources without deriving failures or retry decisions from tool logs.
    Protected-material changes and actual resource failures still invalidate
    the Attempt.

    Concrete model IDs and the CLI [1m] selector are supported. Initialization
    and response-model evidence must agree with the Profile; terminal usage for
    that exact model may supply evidence when assistant messages are absent.
    Auxiliary CLI models never stand in for the requested response model.
    Unresolved aliases, missing evidence and mismatches cannot report success.

    Default SIGINT capture spans provider execution, output validation, raw
    archival and resource cleanup. One check after cleanup selects the handoff
    result using the already committed trace. Diagnostic persistence performs
    no further cancellation checks. Custom handlers are not overridden.
    """

    def __init__(self, *, release_registry: RuntimeReleaseRegistry, artifact_host: ModuleArtifactHost,
                 workspace_root: Path, cli_path: Path | str, read_only_dependencies: tuple[Path, ...] = (),
                 process_runner: Callable = run_cli_process,
                 adapter_binding: tuple[str, str] = _CURRENT_BINDING,
                 progress_observer: Callable[[CliProcessProgress], None] | None = None) -> None:
        """Bind trusted resources and the current executable Adapter identity.

        adapter_binding is claude_cli_adapter@v3. Old Profile records remain
        readable and committed replay is independent of this Adapter, but new
        execution needs an explicit current Profile; no historical pair is
        silently reinterpreted. Agent drafts use scratch as cwd and the write
        root, with ../materials/<name> read-only. The complete prompt is frozen
        before execution, including any Runtime resource description.
        read_only_dependencies are trusted existing paths, never task-supplied
        strings; temporary self-tests require these roots in their exact live binding.
        Shell-capable calls use the Python environment running Runtime: its bin
        directory leads PATH and its installation roots are read-only. These
        fixed runtime resources are separate from optional additional dependencies;
        no Python selector or fallback is exposed. Tool-free calls gain no such
        additional directories or task tools.
        This constructor resolves paths only. It neither logs in nor calls Claude.

        Args:
            release_registry: Exact definitions and execution Profiles.
            artifact_host: Trusted input/output byte storage.
            workspace_root: Runtime-owned directory for isolated Attempts.
            cli_path: Existing installed Claude executable.
            read_only_dependencies: Explicit trusted read roots; no task discovery.
            process_runner: Runtime process executor or a test-owned double.
            adapter_binding: Exact currently implemented pair.
            progress_observer: Optional callable receiving volatile
                CliProcessProgress snapshots while each CLI process runs: process
                facts plus one safe current-event summary (init, model activity,
                tool request or result with a safe category, final result, or a
                declared command bound by Runtime). Never content, arguments,
                output or history. Delivery is in order through a bounded
                buffer, may drop updates for a slow observer (reported as
                updates_dropped) and never changes execution, trace or result.
                None keeps the original arguments to process_runner and
                LocalCommandSession.
        Raises:
            TypeError: progress_observer is not callable.
            ValueError: Unknown adapter identity or invalid descriptor.
            OSError: Executable or a dependency path cannot be resolved.
        Effects:
            Resolves paths only; no provider invocation, registration or login.
        """
        _validate_binding(adapter_binding)
        if progress_observer is not None and not callable(progress_observer):
            raise TypeError("progress_observer must be callable")
        self._progress_observer = progress_observer
        self.executor_adapter_id, self.executor_adapter_revision = adapter_binding
        self._registry = release_registry
        self._artifacts = artifact_host
        self._workspace_root = Path(workspace_root).resolve()
        self._cli_path = Path(cli_path).resolve(strict=True)
        self._dependencies = tuple(Path(item).resolve(strict=True) for item in read_only_dependencies)
        self._run = process_runner
        self._tool_factory = None
        self._tool_definitions = []
        self.descriptor = AgentExecutionAdapterDescriptor(
            adapter_contract_version="v1",
            adapter_id=self.executor_adapter_id, adapter_revision=self.executor_adapter_revision,
            provider_id="anthropic", transport_family="cli", transport_kind="claude_cli",
            runtime_package_id="agent_runtime_core", runtime_package_version=runtime_package_version(),
            supported_context_modes=("stateless",), supported_read_isolation_modes=("entitled_refs",),
            supported_output_constraint_modes=("prompt_only_json", "native_structured_output"),
            supported_execution_modes=("agent", "tool_free"),
            supported_input_delivery_modes=("inline",), supported_network_policies=("denied",),
            supports_dynamic_operation_authorization=False, admission_state="integration_tested",
        )
        self.descriptor.validate()

    def bind_tool_session_factory(self, factory, definitions):
        """Attach the self-test callback factory selected during preparation.

        factory supplies definitions and open_session(request); definitions is
        the exact JSON tool table already frozen for this request. Preparation
        calls this method, never model-authored task data. It retains the factory
        and a private copy of the table, but opens no session or CLI process.

        Returns None. A different factory on this Adapter raises PermissionError;
        a table that differs from factory.definitions raises ValueError. Execution
        separately validates the exact Profile tools and live resource binding
        before opening a session. Native tools need no callback factory, and this
        binding neither issues a domain grant nor enables production Gateway input.
        """
        from .invocation_tool_definition import tool_definition_records
        if self._tool_factory is not None and self._tool_factory is not factory:
            raise PermissionError("Adapter already belongs to another callback factory")
        if tool_definition_records(factory.definitions) != definitions:
            raise ValueError("factory differs from frozen tool definitions")
        self._tool_factory = factory
        self._tool_definitions = json.loads(json.dumps(definitions, allow_nan=False))

    def build_command(self, *, profile, settings: dict, output_schema: dict | None, local_commands=None, provider_tools=None) -> list[str]:
        """Render validated fields using Runtime-generated settings and schema.

        Used internally by execute; it is not an execution or permission port.
        Callers execute normalized requests, not arbitrary settings or raw flags.
        Prompt bytes are supplied separately on stdin. Empty tools are explicit.

        Args:
            profile: Exact Profile already chosen for this invocation.
            settings: Internal settings generated from trusted resources by execute.
            output_schema: Mechanically projected native schema, or None for
                prompt_only_json. The full canonical schema remains authoritative.
            local_commands: Trusted LocalCommandSession, or None. It supplies
                one private MCP endpoint; task data cannot supply raw servers.
        Returns:
            Actual argv as separate strings; never a shell command string.
        Raises:
            ValueError: Unsupported fields, exact binding mismatch, or a schema
                inconsistent with the requested output mode.
        Effects:
            Pure rendering; does not authorize tools, run a process or write files.
        """
        _execution_expectation(profile, (self.executor_adapter_id, self.executor_adapter_revision))
        if (output_schema is not None) != (profile.output_constraint_mode == NATIVE_STRUCTURED_OUTPUT):
            raise ValueError("CLI schema presence differs from Profile output constraint mode")
        tools = ",".join(NATIVE_TOOLS[name] for name in profile.tool_policy if name in NATIVE_TOOLS)
        if local_commands is not None and type(local_commands) is not LocalCommandSession:
            raise TypeError("local_commands must be the exact Runtime LocalCommandSession")
        mcp_config = {"mcpServers": {}} if local_commands is None else local_commands.mcp_config
        allowed = tools if local_commands is None else tools + "," + LOCAL_COMMAND_CLI_TOOL_NAME
        callback_names = set(profile.tool_policy) - NATIVE_TOOLS.keys()
        if callback_names:
            if type(provider_tools) is not ProviderToolSessionBridge or provider_tools.cli_tools != {
                    "mcp__runtime_tools__" + name for name in callback_names}:
                raise PermissionError("Profile callbacks require their exact live tool bridge")
            mcp_config = {"mcpServers": {**mcp_config["mcpServers"], **provider_tools.mcp_config["mcpServers"]}}
            allowed = ",".join(filter(None, (allowed, *sorted(provider_tools.cli_tools))))
        elif provider_tools is not None:
            raise ValueError("unused provider tool bridge")
        argv = [str(self._cli_path), "-p", *(["--safe-mode"] if local_commands is None and provider_tools is None else []), "--restricted", "--disable-slash-commands",
                "--strict-mcp-config", "--mcp-config", json.dumps(mcp_config, separators=(",", ":")), "--setting-sources", "",
                "--no-chrome", "--no-session-persistence", "--model", profile.model_id,
                "--effort", profile.reasoning_profile, "--permission-mode", "auto",
                "--output-format", "stream-json", "--verbose", "--tools", tools, "--allowedTools", allowed,
                "--settings", json.dumps(settings, separators=(",", ":"))]
        if output_schema is not None:
            argv.extend(("--json-schema", json.dumps(output_schema, separators=(",", ":"))))
        for directory in settings.get("permissions", {}).get("additionalDirectories", ()):
            argv.extend(("--add-dir", directory))
        return argv

    def execute(self, request: AuthorizedAgentExecutionRequest,
                host: AuthorizedAgentExecutionHost) -> AgentExecutionResult:
        """Execute with exact resources and archive raw streams and final metadata.

        Args:
            request: AuthorizedAgentExecutionRequest with exact Module/Profile,
                Prompt, schema and authorized input references, not raw CLI flags.
            host: Trusted operation authorization or live self-test resource host.
        Returns:
            AgentExecutionResult with validated output or an actual typed failure;
            original streams, observed model and actual Runtime resource records
            stay in its trace. Detailed log parsing belongs to Inspection;
            execution completion is not a business approval or behavior verdict.
        Raises:
            ValueError: Invalid request, unsupported configuration or identity.
            PermissionError: Missing/expired authorization or live resources.
            Exception: Existing integrity/resource faults before transport begins.
        Effects:
            Stages exact authorized bytes, launches one isolated CLI process and
            commits output/trace via existing ports. Temporary resources are
            cleaned on completion, failure or interruption. No model reselection,
            raw settings passthrough, registration or automatic SDK fallback.
        """
        if type(request) is not AuthorizedAgentExecutionRequest:
            raise ValueError("request must be an exact AuthorizedAgentExecutionRequest")
        request.validate()
        profile = self._registry.get_execution_profile(request.execution_profile_ref, request.execution_profile_sha256)
        expectation = _execution_expectation(profile, (self.executor_adapter_id, self.executor_adapter_revision))
        callback_names = set(profile.tool_policy) - NATIVE_TOOLS.keys()
        if callback_names:
            if request.self_test_binding_ref is None or self._tool_factory is None:
                raise PermissionError("callbacks require a trusted self-test Factory")
            if callback_names != {item["name"] for item in self._tool_definitions} or "sandbox_command_execute" in callback_names:
                raise PermissionError("callback table differs from Profile or conflicts with commands")
            host.validate_provider_tool_session(request, factory=self._tool_factory, definitions=self._tool_definitions)
        def validate_self_test(value):
            validator = getattr(host, "validate_self_test_binding", None)
            if not callable(validator):
                raise PermissionError("self-test requires bounded Runtime resources")
            validator(value, adapter=self, artifact_host=self._artifacts, workspace_root=self._workspace_root,
                      read_only_dependencies=self._dependencies)
        prepared = prepare_registered_invocation_context(
            request=request, release_registry=self._registry, artifact_host=self._artifacts,
            expectation=expectation,
            self_test_validator=validate_self_test,
        )
        from .invocation_tool_definition import self_test_cancellation_callbacks
        cancellation = self_test_cancellation_callbacks(host, request)
        with _capture_cli_interrupts() as interrupted:
            result, pending_detail, cleanup_error = None, None, None
            try:
                with ExitStack() as cleanup:
                    try:
                        result = self._execute(request, host, prepared, cleanup, cancellation=cancellation)
                    except TerminalAdapterFailure as failure:
                        result, pending_detail = failure.result, failure.pending_failure_detail
            except Exception as exc:
                if result is None:
                    raise
                cleanup_error = exc
            # One handoff for both success and failure, after their trace commits
            # and resource cleanup. An interrupted timeout must not allow retry.
            return finalize_adapter_result(artifact_host=self._artifacts, request=request, result=result,
                pending_failure_detail=pending_detail, interruption_requested=lambda: interrupted.requested or (
                    bool(cancellation) and cancellation["user_cancel_requested"]()),
                cleanup_error=cleanup_error, interruption_code="claude_cli_interrupted",
                cleanup_failure_code="claude_cli_cleanup_failed")

    def _execute(self, request, host, prepared, cleanup, *, cancellation) -> AgentExecutionResult:
        profile = prepared.profile
        result: dict = {}
        trace: dict = {"transport": "claude_cli",
                       "model": profile.model_id, "effort": profile.reasoning_profile,
                       "module_run_id": request.module_run_id, "variant_id": request.variant_id,
                       "attempt_id": request.attempt_id}
        policy_refusal: str | None = None
        event_error: str | None = None
        local_commands = None
        provider_tools = None
        resources_body = None
        channel = events = None

        def usage_fields():
            raw = result.get("usage")
            invalid = raw is not None and type(raw) is not dict
            raw = raw if type(raw) is dict else {}
            values = []
            for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
                value = raw.get(key)
                if value is not None and (type(value) is not int or value < 0):
                    invalid = True
                    value = None
                values.append(value)
            incoming, outgoing, read, created = values
            total = incoming + read + created if all(value is not None for value in (incoming, read, created)) else None
            return {"input_tokens": total, "output_tokens": outgoing,
                    "cache_read_tokens": read, "cache_creation_tokens": created}, invalid

        def fail(failure_class, failure_code, message, *, retry="retry_denied", cause=None, terminal_status="failed"):
            trace["adapter_failure"] = {"failure_class": failure_class, "failure_code": failure_code,
                "message": message, "retry_disposition_id": retry, "terminal_status": terminal_status}
            usage, _ = usage_fields()
            raise_terminal_failure(
                artifact_host=self._artifacts, request=request, profile=profile,
                failure_class=failure_class, failure_code=failure_code, message=message,
                provider_response=str(result.get("result", "")), retry_disposition_id=retry,
                trace=trace, cause=cause, **usage,
                transport_exit_code=trace.get("exit_code"),
                terminal_status=terminal_status,
                defer_failure_detail=True,
            )

        try:
            native_schema = (claude_native_output_schema(prepared.registered_output_schema)
                             if profile.output_constraint_mode == NATIVE_STRUCTURED_OUTPUT else None)
        except NativeOutputSchemaProjectionError as exc:
            fail("schema", "native_output_schema_projection_unsupported", str(exc), cause=exc)
        def observe(line: str) -> bool:
            nonlocal result, event_error
            if not line.strip():
                return True
            try:
                event = decode_cli_event(line)
            except ValueError:
                # Raw non-result diagnostics are archived by the process runner.
                return True
            kind, subtype = event.get("type"), event.get("subtype")
            if kind == "system" and subtype == "init":
                trace["initialization"] = {key: event.get(key) for key in ("model", "claude_code_version")}
            elif kind == "result":
                if result:
                    event_error = "CLI returned multiple terminal results"
                result = event
                trace["result"] = event
            message = event.get("message")
            if kind == "assistant" and isinstance(message, dict) and message.get("model"):
                models = trace.setdefault("response_models", [])
                if message["model"] not in models:
                    models.append(message["model"])
            if events is not None:
                events.record(event)
            return event_error is None

        stage = "workspace_preparation"
        try:
            attempt = prepare_attempt_workspace(workspace_root=self._workspace_root, attempt_identity={
                "attempt_id": request.attempt_id, "module_run_id": request.module_run_id,
                "variant_id": request.variant_id, "module_release_sha256": prepared.module.release_sha256,
                "execution_profile_sha256": profile.release_sha256,
                "prompt_envelope_sha256": request.prompt_envelope_sha256,
                "execution_authorization_binding_ref": request.execution_authorization_binding_ref,
                "execution_authorization_binding_sha256": request.execution_authorization_binding_sha256,
                **({"self_test_binding_ref": request.self_test_binding_ref,
                    "self_test_binding_sha256": request.self_test_binding_sha256}
                   if request.self_test_binding_ref is not None else {}),
            })
            with lease_attempt_workspace(attempt):
                temporary = cleanup.enter_context(private_temporary_directory(prefix="crt-", short_path=True))
                work = attempt / "work"
                materials = work / "materials"
                scratch = work / "scratch"
                writable_draft = profile.attempt_workspace_policy == "own_draft_read_write"
                for directory in (work, materials, *((scratch,) if writable_draft else ())):
                    if directory.is_symlink():
                        policy_refusal = "CLI workspace directory is a symlink"
                        raise AttemptWorkspaceConflictError(policy_refusal)
                    directory.mkdir(mode=0o700, exist_ok=True)
                cwd = scratch if writable_draft else work
                cli_temporary = Path(temporary).resolve()
                material_hashes = {}
                stage = "material_preparation"
                def set_stage(value):
                    nonlocal stage
                    stage = value
                try:
                    material_hashes, resources_body = stage_attempt_materials(
                        request=request, host=host, profile=profile, materials=materials,
                        dependencies=self._dependencies, set_stage=set_stage)
                except AttemptWorkspaceConflictError as exc:
                    policy_refusal = str(exc)
                    raise
                python = _runtime_python_executable() if "shell" in profile.tool_policy else None
                python_roots = _runtime_python_read_roots() if python is not None else ()
                read_dependencies = tuple(dict.fromkeys((*python_roots, *self._dependencies)))
                private_paths = (cli_temporary, self._workspace_root, Path.home() / ".codex", Path.home() / ".claude",
                                 Path.home() / ".claude.json", Path.home() / "Library/Keychains")
                if any(private.resolve().is_relative_to(dep) or dep.is_relative_to(private.resolve())
                       for private in private_paths for dep in read_dependencies):
                    raise PermissionError("Read-only dependencies overlap private Provider state or credentials")
                if self._progress_observer is not None:
                    channel = CliProgressChannel(self._progress_observer)
                    events = _ClaudeEventProgress(channel, native_structured_output=native_schema is not None)
                if resources_body is not None and parse_local_resources(resources_body)["commands"]:
                    stage = "local_command_preparation"
                    observation = {} if events is None else {"on_declared_command": events.declared_command}
                    local_commands = cleanup.enter_context(LocalCommandSession(request=request, profile=profile, host=host, adapter=self,
                        artifact_host=self._artifacts, workspace_root=self._workspace_root, resources_body=resources_body,
                        source_root=materials / "source", scratch_root=scratch, read_only_dependencies=self._dependencies,
                        **observation))
                if self._tool_factory is not None:
                    stage = "provider_tool_preparation"
                    provider_tools = cleanup.enter_context(ProviderToolSessionBridge(request=request, host=host,
                        factory=self._tool_factory, definitions=self._tool_definitions, timeout_seconds=profile.timeout_seconds))
                    if events is not None:
                        events.bind_callback_tools(provider_tools.cli_tools)
                settings = {
                    "permissions": {"blockReadsOutsideWorkingDirectories": True,
                        "additionalDirectories": [str(materials), *map(str, read_dependencies)]},
                    "sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True, "failIfUnavailable": True,
                        "allowUnsandboxedCommands": False,
                        "filesystem": {"denyRead": ["/"],
                            "allowRead": [str(cwd), str(materials), str(cli_temporary), "/bin", "/usr/bin", "/usr/lib",
                                          "/System", "/Library", "/dev", *map(str, read_dependencies)],
                            "denyWrite": [str(materials), *map(str, read_dependencies),
                                "/tmp/claude", "/private/tmp/claude",
                                str(Path.home() / ".npm/_logs"), str(Path.home() / ".claude")]
                                if writable_draft else ["/"],
                            "allowWrite": [str(cwd), str(cli_temporary)] if writable_draft else []},
                        "network": {"allowedDomains": [], "strictAllowlist": True,
                                    "allowAllUnixSockets": False, "allowLocalBinding": False}},
                }
                if local_commands is not None or provider_tools is not None:
                    settings.update(claudeMdExcludes=["**"], autoMemoryEnabled=False, disableAllHooks=True, enabledPlugins={})
                    settings["sandbox"]["filesystem"]["denyRead"].extend(str(item.private_root) for item in (local_commands, provider_tools) if item is not None)
                argv = self.build_command(profile=profile, settings=settings, output_schema=native_schema,
                                          local_commands=local_commands, provider_tools=provider_tools)
                # One filtered environment serves the preflight and the real call, so host
                # secrets such as a definition-store DSN never reach any Claude CLI process.
                environment = HOST_PLATFORM.provider_environment(os.environ, _ENVIRONMENT_KEYS)
                bins = [str(dep / "bin") for dep in self._dependencies if (dep / "bin").is_dir()]
                python_bins = [str(python.parent)] if python is not None else []
                environment.update(PATH=os.pathsep.join(dict.fromkeys([*python_bins, *bins, "/usr/bin", "/bin", "/usr/sbin", "/sbin"])),
                    TMPDIR=str(cli_temporary), CLAUDE_CODE_TMPDIR=str(cli_temporary),
                    PYTHONDONTWRITEBYTECODE="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                    GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
                stage = "cli_preflight"
                version = _run_cli_preflight([str(self._cli_path), "--version"], environment=environment,
                                             deadline=invocation_deadline(host, request)).strip()
                help_text = _run_cli_preflight([str(self._cli_path), "--help"], environment=environment,
                                               deadline=invocation_deadline(host, request))
                required = ("--safe-mode", "--restricted", "--tools", "--settings", "--effort", "--strict-mcp-config", "--add-dir")
                if any(flag not in help_text for flag in required) or (native_schema is not None and "--json-schema" not in help_text):
                    raise ValueError("configured Claude CLI lacks a required option")
                prompt = prepared.prompt
                trace.update(argv=argv, environment=environment, cwd=str(cwd), cli_version=version, settings=settings,
                             actual_prompt=prompt, material_sha256=material_hashes, timeout_seconds=profile.timeout_seconds,
                             executor_adapter_id=self.executor_adapter_id, executor_adapter_revision=self.executor_adapter_revision,
                             prompt_envelope_sha256=request.prompt_envelope_sha256,
                             execution_profile_ref=profile.release_ref, execution_profile_sha256=profile.release_sha256)
                stage = "provider_invocation"
                command_cleanup_error = None
                try:
                    launch_options = {}
                    if request.self_test_binding_ref is not None:
                        launch_options["launch_guard"] = lambda launch: host.guard_self_test_launch(
                            request, launch, adapter=self, artifact_host=self._artifacts,
                            workspace_root=self._workspace_root, read_only_dependencies=self._dependencies)
                        launch_options.update(cancellation)
                    if channel is not None:
                        launch_options["progress_channel"] = channel
                    process = self._run(argv=argv, prompt=prompt, cwd=cwd, environment=environment,
                                        timeout_seconds=profile.timeout_seconds, on_stdout_line=observe,
                                        deadline_monotonic=invocation_deadline(host, request),
                                        **launch_options)
                    trace.update(exit_code=process.returncode, stdout=process.stdout, stderr=process.stderr,
                                 process_output_complete=True, **captured_cli_streams(process))
                finally:
                    if provider_tools is not None:
                        try:
                            provider_tools.close()
                        except Exception as exc:
                            command_cleanup_error = exc
                            trace["provider_tool_cleanup_error"] = {"error_type": type(exc).__name__, "message": str(exc)}
                        finally:
                            trace["local_callback_calls"] = provider_tools.records
                            trace["local_callback_cli_tools"] = sorted(provider_tools.cli_tools)
                    if local_commands is not None:
                        try:
                            local_commands.close()
                        except Exception as exc:
                            command_cleanup_error = exc
                            trace["local_command_cleanup_error"] = {"error_type": type(exc).__name__, "message": str(exc)}
                        finally:
                            trace["local_command_calls"] = local_commands.records
                            trace["local_command_cli_tool_name"] = LOCAL_COMMAND_CLI_TOOL_NAME
                    if resources_body is not None:
                        try:
                            assert_local_materials_unchanged(resources_body, materials_root=materials)
                        except Exception as exc:
                            policy_refusal = "read-only material tree changed or unavailable"
                            trace["material_integrity_error"] = str(exc)
                    for name, digest in material_hashes.items():
                        target = Path(name)
                        try:
                            intact = (target.resolve() == target and target.is_file()
                                      and hashlib.sha256(target.read_bytes()).hexdigest() == digest)
                        except (OSError, RuntimeError):
                            intact = False
                        if not intact:
                            policy_refusal = "read-only material changed or unavailable"
                if local_commands is not None or provider_tools is not None:
                    stage = "local_command_validation"
                    if command_cleanup_error is not None:
                        raise command_cleanup_error
                    if local_commands is not None:
                        local_commands.validate_completion()
                    if provider_tools is not None:
                        provider_tools.validate_completion()
                    stage = "provider_invocation"
        except (Exception, CliProcessInterrupted) as exc:
            trace.update(stage=stage, error=str(exc))
            # Command validation propagates another process's failure. Its bytes
            # are in local_command_calls; keep the Provider's captured log intact.
            if stage != "local_command_validation" and isinstance(exc, (
                    subprocess.CalledProcessError, subprocess.TimeoutExpired, CliProcessInterrupted)):
                trace.update(captured_cli_streams(exc))
                for stream in ("stdout", "stderr"):
                    value = getattr(exc, stream) or ""
                    trace[stream] = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
                trace["process_output_complete"] = False
                trace["exit_code"] = getattr(exc, "returncode", None)
                if getattr(exc, "stop_reason", None) is not None:
                    trace["stop_reason"] = exc.stop_reason
                if getattr(exc, "prior_stop_reason", None) is not None:
                    trace["prior_stop_reason"] = exc.prior_stop_reason
                if getattr(exc, "cleanup_error", None) is not None:
                    trace["cleanup_error"] = exc.cleanup_error
                if getattr(exc, "stream_error", None) is not None:
                    trace["stream_error"] = exc.stream_error
            if isinstance(exc, CliProcessStartupError):
                # No capture exists; keep whether a created child was conclusively stopped.
                trace["process_created"] = exc.process_created
                if exc.cleanup_error is not None:
                    trace["cleanup_error"] = exc.cleanup_error
            if event_error:
                trace["event_error"] = event_error
            if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)) and invocation_budget_expired(host, request):
                fail("timeout", "claude_cli_timeout", "Runtime work deadline or Provider timeout expired", cause=exc)
            if isinstance(exc, SelfTestResourceUnavailableError):
                fail("authorization", "self_test_resources_unavailable", str(exc), cause=exc)
            if policy_refusal:
                trace["policy_refusal_reason"] = policy_refusal
                fail("policy_violation", "ADAPTER_POLICY_VIOLATION", policy_refusal, cause=exc)
            if isinstance(exc, LocalResourceError):
                fail("dependency_unavailable" if exc.error_code == "ADAPTER_CAPABILITY_UNSUPPORTED" else
                     "policy_violation" if exc.error_code == "ADAPTER_POLICY_VIOLATION" else "schema",
                     exc.error_code, str(exc), cause=exc)
            if stage == "local_command_preparation" and isinstance(exc, NotImplementedError):
                fail("dependency_unavailable", "ADAPTER_CAPABILITY_UNSUPPORTED", str(exc), cause=exc)
            if stage == "local_command_validation":
                fail("unknown", "ADAPTER_CONFORMANCE_FAILED", str(exc), cause=exc)
            if stage == "authorized_input_read":
                raise
            if isinstance(exc, CliProcessInterrupted):
                # The owned CLI preflight now stops on user interruption too; still a cancellation.
                fail("cancelled", "claude_cli_interrupted", "Claude CLI interrupted by user",
                     terminal_status="cancelled", cause=exc)
            if stage != "provider_invocation":
                cls = "schema" if stage == "material_preparation" and isinstance(exc, ValueError) else "dependency_unavailable"
                fail(cls, "ADAPTER_REQUEST_INVALID" if cls == "schema" else "ADAPTER_BINDING_UNAVAILABLE", str(exc), cause=exc)
            if isinstance(exc, subprocess.TimeoutExpired):
                fail("timeout", "claude_cli_timeout", "Claude CLI exceeded the configured timeout", retry="retry_allowed", cause=exc)
            if event_error and trace.get("stop_reason") in (None, "observer_stopped"):
                fail("provider", "claude_cli_result_missing_or_invalid", event_error, cause=exc)
            fail("transport", "claude_cli_process_failed", str(exc), cause=exc)
        if policy_refusal:
            trace["policy_refusal_reason"] = policy_refusal
            fail("policy_violation", "ADAPTER_POLICY_VIOLATION", policy_refusal)
        if result and (trace.get("exit_code") != 0 or result.get("is_error") is True):
            diagnostic = str(result.get("result", "")) + " " + str(result.get("errors", []))
            if any(token in diagnostic.lower() for token in ("session limit", "usage limit", "quota exceeded", "credit balance")):
                fail("quota", "provider_quota_exhausted", "Claude reported an exhausted provider quota")
            if result.get("api_error_status") == 401:
                fail("authentication", "claude_cli_authentication_failed", "Claude authentication failed")
            if result.get("api_error_status") == 403:
                fail("authorization", "claude_cli_authorization_failed", "Claude Provider refused this request")
            if result.get("api_error_status") == 429:
                fail("rate_limit", "claude_cli_rate_limited", "Claude reported a rate limit", retry="retry_allowed")
        if "initialization" not in trace or event_error or not result:
            fail("provider", "claude_cli_result_missing_or_invalid", event_error or "CLI initialization or terminal result is missing")
        if trace["exit_code"] != 0 or result.get("is_error") is not False or result.get("subtype") != "success":
            fail("provider", "claude_cli_error_result", "Claude CLI did not complete successfully", retry="retry_allowed")
        usage, invalid_usage = usage_fields()
        if invalid_usage:
            fail("schema", "ADAPTER_OUTPUT_INVALID", "Claude CLI returned invalid usage metadata")
        expected_model = _model_identity(profile.model_id)
        observed_models = trace.get("response_models", [])
        if not observed_models:
            # Some structured-output streams omit assistant messages. Only the
            # exact requested model's terminal usage can supply that evidence;
            # CLI housekeeping models are not the review's response model.
            reported = result.get("modelUsage", {})
            reported = reported.get(profile.model_id) if isinstance(reported, dict) else None
            if (isinstance(reported, dict) and type(reported.get("outputTokens")) is int
                    and reported["outputTokens"] > 0 and isinstance(reported.get("canonicalModel"), str)):
                observed_models = [reported["canonicalModel"]]
        trace["observed_response_models"] = observed_models
        if not observed_models:
            fail("provider", "claude_cli_model_identity_unavailable", "CLI returned no verifiable response model")
        if (_model_identity(trace["initialization"].get("model")) != expected_model
                or any(_model_identity(model) != expected_model for model in observed_models)):
            fail("provider", "claude_cli_model_identity_mismatch",
                 "Observed CLI model differs from the requested Profile")
        try:
            payload = result.get("structured_output")
            if payload is None:
                payload = decode_cli_event(result.get("result", ""))
            if not isinstance(payload, dict):
                raise ValueError("Claude final output must be a JSON object")
            Draft202012Validator(prepared.registered_output_schema).validate(payload)
            canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        except (ValueError, TypeError, ValidationError, RecursionError) as exc:
            fail("schema", "ADAPTER_OUTPUT_INVALID", str(exc), cause=exc)
        submission = OutputSubmission(output_slot_id="result", local_handle="output/result.json")
        try:
            host.stage_output_bytes(submission, canonical)
        except PermissionError as exc:
            # Usage and trace have already been observed. Retain them even when
            # the resource boundary prevents the output becoming consumable.
            fail("authorization", "self_test_resources_unavailable" if request.self_test_binding_ref is not None
                 else "output_authorization_refused", str(exc), cause=exc)
        trace_ref, trace_sha256 = commit_attempt_trace_json(self._artifacts, request, trace)
        return completed_adapter_result(profile=profile, request=request, outputs=(submission,),
            tool_operation_ref_ids=(), trace_ref=trace_ref, trace_sha256=trace_sha256,
            **usage)


__all__ = ["ClaudeAdapter"]
