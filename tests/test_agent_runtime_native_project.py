"""Native project execution: option validation, unchanged defaults, rendering, records and CLI forwarding.

Real Provider coverage of the same mode lives in tests/test_agent_runtime_pattern_examples.py
(test_real_cli_native_project_example), gated by AGENT_RUNTIME_REAL_RUN=1.
"""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from agent_runtime import module_requirements_preset, run_local_workflow_test
from agent_runtime.execution.execution_local_invocation import _execution_profile_for_requirements
from agent_runtime.invocation import invocation_claude_cli_execution as claude
from agent_runtime.invocation import invocation_codex_module_invocation as codex
from agent_runtime.invocation.invocation_tool_definition import (
    NativeProjectUnsupportedError, validate_native_project,
)
from agent_runtime.testing import conformance_local_test_run as local_test_run
from agent_runtime.testing.execution_local_test_run import build_parser


def _requirements(preset="code_change", **changes):
    options = {"mcp_connections": ("team_data",)} if preset == "mcp_data" else {}
    return replace(module_requirements_preset(preset, **options), **changes)


def _profile(transport, preset="code_change", **changes):
    choice = {} if transport == "claude_cli" else {"model_id": "gpt-6-astra", "reasoning_profile": "xhigh"}
    return _execution_profile_for_requirements(_requirements(preset, **changes), transport_kind=transport, **choice)


def _claude_adapter(tmp_path, *, native_project, mcp=None, permits=()):
    cli = tmp_path / "claude.exe"
    cli.write_bytes(b"")
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return claude.ClaudeAdapter(release_registry=None, artifact_host=None, workspace_root=tmp_path / "attempts",
        cli_path=cli, project_directory=project, mcp_servers=mcp, command_permits=permits,
        native_project=native_project)


def _render(adapter, profile, *, declared=()):
    settings = ({"autoMemoryEnabled": False, "disableAllHooks": True} if adapter._native_project else
                {"permissions": {"blockReadsOutsideWorkingDirectories": True,
                                 "blockWritesOutsideWorkingDirectories": True, "additionalDirectories": []}})
    return adapter.build_command(profile=profile, settings=settings, output_schema={"type": "object"},
        mcp_config_path=Path("mcp.json") if declared else None, declared_mcp=declared, write_rule="./**")


def _allowed(argv):
    return argv[argv.index("--allowedTools") + 1:argv.index("--settings")]


# --- Validation -------------------------------------------------------------------------------

@pytest.mark.deterministic
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
@pytest.mark.parametrize("preset", ["code_change", "mcp_data"])
def test_native_project_accepts_the_existing_project_shapes(transport, preset):
    host = "host" if transport == "codex_cli" else "configured"
    validate_native_project(True, profile=_profile(transport, preset), codex_execution_mode=host)


@pytest.mark.deterministic
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
@pytest.mark.parametrize("preset,changes", [
    ("structured_output", {}),
    ("file_review", {}),
    ("code_change", {"network_policy": "denied"}),
    ("code_change", {"tool_policy": ("read", "search", "shell")}),
    ("code_change", {"tool_policy": ("edit", "read", "search")}),
    ("code_change", {"tool_policy": ("edit", "read", "search", "shell", "lookup_case")}),
])
def test_native_project_refuses_other_shapes_without_downgrade(transport, preset, changes):
    host = "host" if transport == "codex_cli" else "configured"
    try:
        profile = _profile(transport, preset, **changes)
    except ValueError:
        # Codex cannot even form this Profile (no shell, or a callback tool): refused earlier, never downgraded.
        assert transport == "codex_cli"
        return
    with pytest.raises(NativeProjectUnsupportedError) as failure:
        validate_native_project(True, profile=profile, codex_execution_mode=host)
    assert failure.value.error_code == "ADAPTER_CAPABILITY_UNSUPPORTED"


@pytest.mark.deterministic
def test_codex_native_project_requires_the_explicit_host_choice():
    with pytest.raises(NativeProjectUnsupportedError, match="codex_execution_mode"):
        validate_native_project(True, profile=_profile("codex_cli"), codex_execution_mode="configured")


@pytest.mark.deterministic
def test_antigravity_is_refused():
    profile = _execution_profile_for_requirements(module_requirements_preset("file_review"),
        transport_kind="antigravity_cli", model_id="m", reasoning_profile="high")
    with pytest.raises(NativeProjectUnsupportedError):
        validate_native_project(True, profile=profile)


@pytest.mark.deterministic
@pytest.mark.parametrize("value", [None, 1, "true", [], {}])
def test_option_must_be_a_bool_and_is_checked_before_setup(tmp_path, value):
    root = tmp_path / "must_not_create"
    with pytest.raises(ValueError, match="native_project"):
        run_local_workflow_test(root, "missing", input_payload={}, native_project=value)
    assert not root.exists()


@pytest.mark.deterministic
@pytest.mark.parametrize("arguments,message", [
    ({}, "project_directory"),
    ({"project_directory": Path("."), "command_permits": ("python:*",)}, "command_permits"),
    ({"project_directory": Path("."), "tool_session_factory": object()}, "callback"),
])
def test_run_refuses_incompatible_native_input_before_setup(tmp_path, arguments, message):
    root = tmp_path / "must_not_create"
    with pytest.raises(NativeProjectUnsupportedError, match=message):
        run_local_workflow_test(root, "missing", input_payload={}, native_project=True, **arguments)
    assert not root.exists()


@pytest.mark.deterministic
def test_codex_host_without_native_project_keeps_its_exact_shape():
    with pytest.raises(codex.CodexCapabilityUnsupportedError):
        codex.validate_codex_execution_mode("host", profile=_profile("codex_cli", "mcp_data"))
    codex.validate_codex_execution_mode("host", profile=_profile("codex_cli", "mcp_data"), native_project=True)


# --- Claude rendering -------------------------------------------------------------------------

@pytest.mark.deterministic
@pytest.mark.parametrize("preset", ["code_change", "mcp_data"])
def test_claude_default_rendering_is_unchanged_by_the_new_option(tmp_path, preset):
    profile = _profile("claude_cli", preset)
    mcp = {"team_data": {"config": {"command": "x"}, "environment_keys": []}}
    declared = ("team_data",) if preset == "mcp_data" else ()
    implicit = claude.ClaudeAdapter(release_registry=None, artifact_host=None, workspace_root=tmp_path / "a",
        cli_path=_claude_adapter(tmp_path, native_project=False)._cli_path, project_directory=tmp_path / "project",
        mcp_servers=mcp)
    explicit = _claude_adapter(tmp_path, native_project=False, mcp=mcp)
    argv = _render(explicit, profile, declared=declared)
    assert argv == _render(implicit, profile, declared=declared)
    assert "--disable-slash-commands" in argv and "Skill" not in argv[argv.index("--tools") + 1]
    assert ("--safe-mode" in argv) is (not declared)
    assert "Bash" not in _allowed(argv) and "PowerShell" not in argv[argv.index("--tools") + 1]


@pytest.mark.deterministic
def test_claude_native_rendering_loads_project_context_and_allows_routine_shell(tmp_path):
    argv = _render(_claude_adapter(tmp_path, native_project=True), _profile("claude_cli"))
    assert "--safe-mode" not in argv and "--disable-slash-commands" not in argv
    assert "--no-session-persistence" in argv and "--strict-mcp-config" in argv
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert not any("bypass" in value.lower() or "dangerously" in value.lower() for value in argv)
    tools = argv[argv.index("--tools") + 1].split(",")
    assert {"Read", "Grep", "Glob", "Edit", "Write", "Bash", "PowerShell", "Skill"} == set(tools)
    assert set(_allowed(argv)) == {"Read", "Grep", "Glob", "Edit(./**)", "Bash", "PowerShell", "Skill"}
    assert json.loads(argv[argv.index("--settings") + 1]) == {"autoMemoryEnabled": False, "disableAllHooks": True}
    assert json.loads(argv[argv.index("--mcp-config") + 1]) == {"mcpServers": {}} and "--add-dir" not in argv


@pytest.mark.deterministic
def test_claude_native_rendering_passes_only_declared_mcp_with_its_native_surfaces(tmp_path):
    mcp = {"team_data": {"config": {"type": "http", "url": "https://mcp.example.invalid/mcp"}, "environment_keys": []}}
    argv = _render(_claude_adapter(tmp_path, native_project=True, mcp=mcp), _profile("claude_cli", "mcp_data"),
                   declared=("team_data",))
    tools = argv[argv.index("--tools") + 1].split(",")
    assert {"ListMcpResourcesTool", "ReadMcpResourceTool", "ToolSearch", "Skill"} <= set(tools)
    assert "mcp__team_data" in _allowed(argv) and "--strict-mcp-config" in argv
    assert argv[argv.index("--mcp-config") + 2] == "mcp.json"


@pytest.mark.deterministic
def test_claude_native_adapter_refuses_permits_and_extra_dependencies(tmp_path):
    with pytest.raises(ValueError, match="native_project"):
        _claude_adapter(tmp_path, native_project=True, permits=("python:*",))
    with pytest.raises(ValueError, match="native_project"):
        claude.ClaudeAdapter(release_registry=None, artifact_host=None, workspace_root=tmp_path / "w",
            cli_path=_claude_adapter(tmp_path, native_project=False)._cli_path, read_only_dependencies=(tmp_path,),
            native_project=True)
    with pytest.raises(ValueError, match="native_project"):
        _claude_adapter(tmp_path, native_project="yes")


# --- Codex rendering --------------------------------------------------------------------------

_CONTEXT_OFF = ("project_doc_max_bytes=0", "skills.include_instructions=false",
                "features.skip_host_skill_discovery=true")


@pytest.mark.deterministic
def test_codex_native_rendering_enables_agents_md_and_skills_under_host_permissions():
    connections = {"team_data": {"config": {"url": "https://mcp.example.invalid/mcp",
                                            "default_tools_approval_mode": "approve"}, "environment_keys": []}}
    host = codex.build_workspace_command(profile=_profile("codex_cli"), main_folder=Path("/project"),
        codex_bin="/codex", permission_profile=None, codex_execution_mode="host")
    native = codex.build_workspace_command(profile=_profile("codex_cli", "mcp_data"), main_folder=Path("/project"),
        codex_bin="/codex", permission_profile=None, codex_execution_mode="host", native_project=True,
        mcp_connections=connections)
    assert all(option in host for option in _CONTEXT_OFF)
    assert not any(option in native for option in _CONTEXT_OFF)
    assert native[native.index("-s") + 1] == "danger-full-access" and 'approval_policy="never"' in native
    assert "agents.enabled=false" in native and 'web_search="disabled"' in native
    assert "features.memories=false" in native and "features.hooks=false" in native
    assert any(value.startswith("mcp_servers.team_data=") for value in native)
    assert not any("dangerously" in value for value in native)


@pytest.mark.deterministic
def test_codex_default_and_host_rendering_are_unchanged():
    permission = codex.codex_permission_profile(write_folders=(Path("/project"),), network_policy="provider_managed")
    configured = dict(profile=_profile("codex_cli"), main_folder=Path("/project"), codex_bin="/codex",
                      permission_profile=permission)
    assert codex.build_workspace_command(**configured) == codex.build_workspace_command(**configured,
                                                                                         native_project=False)
    host = dict(configured, permission_profile=None, codex_execution_mode="host")
    assert codex.build_workspace_command(**host) == codex.build_workspace_command(**host, native_project=False)
    with pytest.raises(NativeProjectUnsupportedError):
        codex.build_workspace_command(**configured, native_project=True)


# --- CLI forwarding ---------------------------------------------------------------------------

@pytest.mark.deterministic
def test_cli_flag_defaults_off_and_forwards_true(tmp_path, monkeypatch):
    parser = build_parser()
    args = ["--root", str(tmp_path), "--workflow", "w", "--input", str(tmp_path / "input.json")]
    assert parser.parse_args(args).native_project is False
    assert parser.parse_args([*args, "--native-project"]).native_project is True
    (tmp_path / "input.json").write_text("{}", encoding="utf-8")
    seen = {}

    def capture(*positional, **keywords):
        seen.update(keywords)
        return {"status": "completed"}
    monkeypatch.setattr(local_test_run, "run_local_workflow_test", capture)
    assert local_test_run.main([*args, "--native-project", "--project-directory", str(tmp_path)]) == 0
    assert seen["native_project"] is True
    seen.clear()
    assert local_test_run.main(args) == 0
    assert seen["native_project"] is False


@pytest.mark.deterministic
def test_packaged_examples_refuse_the_per_call_option(tmp_path):
    with pytest.raises(SystemExit):
        local_test_run.main(["--root", str(tmp_path), "--example", "agent_capability_example", "--native-project"])


# --- Runnable example -------------------------------------------------------------------------

@pytest.fixture
def short_root():
    """A short root with a space: pytest's tmp_path is too deep for Windows' 260-character paths."""
    import shutil
    import tempfile
    import uuid
    root = Path(tempfile.gettempdir()) / f"ar np {uuid.uuid4().hex[:6]}"
    yield root
    shutil.rmtree(root, ignore_errors=True)


@pytest.mark.deterministic
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_native_project_example_prepares_a_project_without_putting_its_facts_in_the_task(short_root, transport):
    pytest.importorskip("mcp")
    from agent_runtime.testing import conformance_pattern_examples as examples
    manifest = examples.prepare_pattern_example(short_root, examples.NATIVE_PROJECT_PATTERN, transport,
                                                model_id="m", reasoning_profile="high")
    project = Path(manifest["project_directory"])
    for path in ("CLAUDE.md", "AGENTS.md", ".claude/skills/stock-report/SKILL.md", ".claude/skills/meeting-notes/SKILL.md",
                 ".agents/skills/stock-report/SKILL.md", ".agents/skills/meeting-notes/SKILL.md",
                 "scripts/summarize_stock.py"):
        assert (project / path).is_file(), path
    marker = manifest["expected"]["marker"]
    assert marker in (project / "CLAUDE.md").read_text(encoding="utf-8")
    task = (Path(manifest["input_path"])).read_text(encoding="utf-8")
    assert marker not in task and "stock-report" not in task and "SKILL" not in task
    argv = manifest["test_run_argv"]
    assert "--native-project" in argv
    assert ("--codex-execution-mode" in argv) is (transport == "codex_cli")
    assert manifest["registered"]["module_release_ref"] == "runtime-module:example_native_project@v1"
    with pytest.raises(ValueError):
        examples.prepare_pattern_example(short_root / "other", examples.NATIVE_PROJECT_PATTERN, "antigravity_cli")
