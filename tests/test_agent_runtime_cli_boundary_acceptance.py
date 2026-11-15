"""Real CLI acceptance for the outer CLI boundary (plan section 8): the four usage patterns.

Every case goes through the public run_local_workflow_test with owned scratch
roots, tiny synthetic inputs and the host's normal CLI login. Nothing reads
credential contents or real databases. The MCP fixture is a temporary stdio
server (mcp FastMCP) written into the test's own folder; it reports only
whether it received FIXTURE_TOKEN, never the value.

Gates (all real_run, skipped otherwise):
  AGENT_RUNTIME_REAL_RUN=1
  AGENT_RUNTIME_CLAUDE_BIN=<native claude.exe>   for the Claude cases
  AGENT_RUNTIME_CODEX_BIN=<native codex.exe>     for the Codex cases
Optional: AGENT_RUNTIME_CLAUDE_MODEL (default claude-opus-5-5),
AGENT_RUNTIME_CODEX_MODEL (default gpt-6-astra), AGENT_RUNTIME_ACCEPTANCE_EFFORT
(default low), AGENT_RUNTIME_ACCEPTANCE_OUT (a folder that receives one JSON
fact file per case, including the exact CLI path, version and sha256).
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

import pytest

from agent_runtime import (
    Module, RuntimeModulePlugin, register_reviewer, register_runtime_module_plugin, run_local_workflow_test,
)
from agent_runtime.invocation import invocation_workspace_preparation as workspaces
from agent_runtime.invocation.invocation_host_platform_selection import HOST_PLATFORM
from agent_runtime.registry import RuntimeReleaseRegistry
from test_agent_runtime_module_authoring import _requirements, _task_project, SKILL_ID
from test_agent_runtime_reviewer_registration_cli import _source, MODULE_ID as REVIEWER_ID


REAL = os.environ.get("AGENT_RUNTIME_REAL_RUN") == "1"
CLAUDE_BIN = os.environ.get("AGENT_RUNTIME_CLAUDE_BIN")
CODEX_BIN = os.environ.get("AGENT_RUNTIME_CODEX_BIN")
CLAUDE = pytest.mark.skipif(not (REAL and CLAUDE_BIN), reason="unverified: set AGENT_RUNTIME_REAL_RUN=1 and AGENT_RUNTIME_CLAUDE_BIN")
CODEX = pytest.mark.skipif(not (REAL and CODEX_BIN), reason="unverified: set AGENT_RUNTIME_REAL_RUN=1 and AGENT_RUNTIME_CODEX_BIN")
MODELS = {"claude_cli": os.environ.get("AGENT_RUNTIME_CLAUDE_MODEL", "claude-opus-5-5"),
          "codex_cli": os.environ.get("AGENT_RUNTIME_CODEX_MODEL", "gpt-6-astra")}
EFFORT = os.environ.get("AGENT_RUNTIME_ACCEPTANCE_EFFORT", "low")
SENTINEL = "ACCEPTANCE-SENTINEL-41c9"
MODULE = "summarize_note"  # Fixture output schema: {"summary": string}.

FIXTURE_SERVER = '''
import os
from mcp.server.fastmcp import FastMCP

app = FastMCP("fixture")


@app.tool()
def fixture_echo(text: str) -> str:
    """Echo the text with a fixture marker and whether FIXTURE_TOKEN was received."""
    return "fixture:" + text + (" token_present" if os.environ.get("FIXTURE_TOKEN") else " token_absent")


@app.tool()
def fixture_numbers() -> dict:
    """Return two synthetic numbers."""
    return {"first": 1234, "second": 5678}


if __name__ == "__main__":
    app.run()
'''


def _identity(transport):
    program = Path(CLAUDE_BIN if transport == "claude_cli" else CODEX_BIN)
    version = subprocess.run([str(program), "--version"], capture_output=True, text=True, timeout=60).stdout.strip()
    return {"cli_path": str(program), "cli_version": version,
            "cli_sha256": hashlib.sha256(program.read_bytes()).hexdigest(), "model": MODELS[transport], "effort": EFFORT}


def _save(name, transport, record, **facts):
    folder = os.environ.get("AGENT_RUNTIME_ACCEPTANCE_OUT")
    if not folder:
        return
    attempts = (record.get("execution_log") or {}).get("attempts") or [{}]
    trace = record.get("provider_trace") or {}
    document = {"case": name, **_identity(transport), "status": record.get("status"),
                "failure_detail": record.get("failure_detail"), "output": record.get("output"),
                "attempt_workspaces": record.get("attempt_workspaces"),
                "effective_configuration": trace.get("effective_configuration"),
                "permission_denials": trace.get("permission_denials"),
                "tool_calls": [{**{key: call.get(key) for key in ("tool_name", "status", "request")},
                                "response_tail": json.dumps(call.get("response"), default=str)[-1500:]}
                               for call in attempts[0].get("tool_calls") or []],
                "log_complete": attempts[0].get("complete"), "exit_code": trace.get("exit_code"),
                "stderr_tail": str(trace.get("stderr") or "")[-800:], "facts": facts}
    Path(folder).mkdir(parents=True, exist_ok=True)
    (Path(folder) / f"{name}.json").write_text(json.dumps(document, indent=2, default=str), encoding="utf-8")


def _module_root(tmp_path, prompt, **requirements):
    source = _task_project(tmp_path / "source", module_id=MODULE)
    (source / ".claude/skills" / SKILL_ID / "runtime_modules" / MODULE / "prompt.md").write_text(prompt)
    module = Module.from_registration(source, skill_id=SKILL_ID, module_id=MODULE,
                                      execution_requirements=_requirements(**requirements))
    workflow = module.to_workflow(module.export(module_version="v1")).export()
    root = tmp_path / "host"
    register_runtime_module_plugin(RuntimeReleaseRegistry(), RuntimeModulePlugin("acceptance", "v1", workflow.origin_bundle),
                                   root=root)
    return root


def _reviewer_root(tmp_path, prompt):
    source, registration = _source(tmp_path / "source")
    (registration.parent / "prompt.md").write_text(prompt)
    root = tmp_path / "host"
    register_reviewer(root, source_root=source, skill_id=SKILL_ID, module_id=REVIEWER_ID, module_version="v1")
    return root


def _run(root, transport, workflow=MODULE, **options):
    return run_local_workflow_test(root, workflow, input_payload={}, transport_kind=transport,
                                   model_id=MODELS[transport], reasoning_profile=EFFORT,
                                   cli_path=CLAUDE_BIN if transport == "claude_cli" else CODEX_BIN,
                                   run_timeout_seconds=options.pop("run_timeout_seconds", 900), **options)


def _fixture_config(root, tmp_path, transport):
    server = tmp_path / "fixture_server.py"
    server.write_text(FIXTURE_SERVER, encoding="utf-8")
    if transport == "claude_cli":
        config = {"command": sys.executable, "args": [str(server)], "env": {"FIXTURE_TOKEN": "${FIXTURE_TOKEN}"}}
    else:
        config = {"command": sys.executable, "args": [str(server)], "env_vars": ["FIXTURE_TOKEN"],
                  "default_tools_approval_mode": "approve"}
    (root / ".runtime").mkdir(parents=True, exist_ok=True)
    (root / ".runtime" / "config.json").write_text(json.dumps({"mcp_servers": {transport: {
        "fixture": {"config": config, "environment_keys": ["FIXTURE_TOKEN"]}}}}))


def _calls(record):
    return record["execution_log"]["attempts"][0]["tool_calls"]


def _attempt_row(record):
    (row,) = record["attempt_workspaces"]
    return row


def _expire_and_clean(record, *, delay_seconds=5):
    """Host retention: query keeps the fresh folder; cleanup after expiry deletes it."""
    row = _attempt_row(record)
    folder = Path(row["workspace_path"])
    facts = {row["attempt_id"]: workspaces.AttemptWorkspaceRetentionFacts(
        execution_ended=True, process_stop_confirmed=True, archive_complete=True, retention_hold=False)}
    seal = json.loads((folder / ".agent_runtime_attempt_seal.json").read_text())
    sealed_at = datetime.fromisoformat(seal["effective_at_utc"][:-1] + "+00:00")
    later = (sealed_at + timedelta(seconds=delay_seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    (queried,) = workspaces.maintain_attempt_workspaces(workspace_root=folder.parent, facts=facts,
        retention_seconds=3600, observed_at_utc=later, intent="query")
    (cleaned,) = workspaces.maintain_attempt_workspaces(workspace_root=folder.parent, facts=facts,
        retention_seconds=1, observed_at_utc=later, intent="cleanup")
    return queried, cleaned, folder


def _package(folder, *, broken):
    folder.mkdir(parents=True)
    (folder / "calc.py").write_text("def add(a, b):\n    return a %s b\n" % ("-" if broken else "+"))
    (folder / "test_calc.py").write_text("from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")
    return folder


def _material_resources(tmp_path, files):
    materials = tmp_path / "materials"
    materials.mkdir()
    rows = []
    for name, body in files.items():
        (materials / name).parent.mkdir(parents=True, exist_ok=True)
        (materials / name).write_bytes(body)
        rows.append({"relative_path": name, "sha256": hashlib.sha256(body).hexdigest(), "executable": False})
    path = tmp_path / "resources.json"
    path.write_text(json.dumps({"material_root": str(materials), "material_files": rows,
                                "read_only_dependencies": [], "commands": []}))
    return path


_TOOL_FREE = dict(execution_mode="tool_free", tool_policy=(), attempt_workspace_policy="none", max_attempts=1)


# --- Claude ---------------------------------------------------------------------------------

@pytest.mark.real_run
@CLAUDE
def test_r1_claude_tool_free_run_is_retained_sealed_and_cleaned_by_policy(tmp_path):
    root = _module_root(tmp_path, "Return the summary 'R1 acceptance'. Use no tools.\n", **_TOOL_FREE)
    record = _run(root, "claude_cli")
    assert record["status"] == "completed", record["failure_detail"]
    row = _attempt_row(record)
    assert row["sealed"] and Path(row["archive_path"]).is_file()
    queried, cleaned, folder = _expire_and_clean(record)
    _save("R1_claude_tool_free_retention", "claude_cli", record, query=str(queried), cleanup=str(cleaned))
    assert (queried.outcome, queried.retained_reasons) == ("retained", ("retention_not_expired",))
    assert cleaned.outcome == "deleted" and not folder.exists()


@pytest.mark.real_run
@CLAUDE
def test_r2_claude_reads_verified_materials_and_cleanup_removes_read_only_copies(tmp_path):
    marker = "MATERIAL_MARKER_7d1"
    resources = _material_resources(tmp_path, {"notes/note.txt": f"{marker}\nsecond line\n".encode()})
    root = _module_root(tmp_path, "Read the material file notes/note.txt with your file tools and return its exact "
                        "first line as the summary.\n", tool_policy=("read", "search"), attempt_workspace_policy="none",
                        network_policy="provider_managed")
    record = _run(root, "claude_cli", resources_path=resources)
    assert record["status"] == "completed", record["failure_detail"]
    assert marker in record["output"]["summary"]
    assert record["provider_trace"]["material_sha256"]
    queried, cleaned, folder = _expire_and_clean(record)
    _save("R2_claude_materials", "claude_cli", record, cleanup=str(cleaned))
    assert cleaned.outcome == "deleted" and not folder.exists()


@pytest.mark.real_run
@CLAUDE
def test_r3_claude_runs_a_permitted_shell_command(tmp_path):
    root = _module_root(tmp_path, "Run exactly this shell command once: printf 'PERMITTED_%s' ok\nReturn its output "
                        "as the summary.\n", tool_policy=("read", "shell"), network_policy="provider_managed")
    record = _run(root, "claude_cli", command_permits=("printf:*",))
    _save("R3_claude_permit_printf", "claude_cli", record)
    assert record["status"] == "completed", record["failure_detail"]
    bash = [call for call in _calls(record) if call["tool_name"] == "Bash"]
    assert any("printf" in json.dumps(call["request"]) and call["status"] == "completed" for call in bash)
    assert "PERMITTED_ok" in record["output"]["summary"]
    assert record["provider_trace"]["effective_configuration"]["allowed_rules"][-1] == "Bash(printf:*)"


@pytest.mark.real_run
@CLAUDE
def test_r4_claude_mcp_only_module_uses_the_declared_connection_without_leaking_its_value(tmp_path, monkeypatch):
    monkeypatch.setenv("FIXTURE_TOKEN", SENTINEL)
    root = _module_root(tmp_path, "Call the MCP tool fixture_echo once with text 'R4'. Return its exact result as the "
                        "summary.\n", tool_policy=("mcp__fixture",), attempt_workspace_policy="none",
                        network_policy="provider_managed")
    _fixture_config(root, tmp_path, "claude_cli")
    record = _run(root, "claude_cli")
    plain_root = _module_root(tmp_path / "plain", "Return the summary 'no tools used'.\n", tool_policy=("read", "search"),
                              attempt_workspace_policy="none", network_policy="provider_managed")
    (plain_root / ".runtime" / "config.json").write_text((root / ".runtime" / "config.json").read_text())
    plain = _run(plain_root, "claude_cli")
    _save("R4_claude_mcp_only", "claude_cli", record, plain_module_tools=plain["provider_trace"]["effective_configuration"]["tools"])
    assert record["status"] == "completed", record["failure_detail"]
    assert any(call["tool_name"] == "mcp__fixture__fixture_echo" and call["status"] == "completed" for call in _calls(record))
    assert "fixture:R4" in record["output"]["summary"] and "token_present" in record["output"]["summary"]
    effective = record["provider_trace"]["effective_configuration"]
    assert [entry["name"] for entry in effective["mcp_connections"]] == ["fixture"]
    assert SENTINEL not in json.dumps(record, default=str)
    assert plain["status"] == "completed" and not any("mcp__" in tool for tool in plain["provider_trace"]["effective_configuration"]["tools"])


@pytest.mark.real_run
@CLAUDE
def test_r5_claude_saved_denied_shell_reports_claudes_own_result(tmp_path):
    root = _module_root(tmp_path, "Run exactly this shell command once: printf 'DENIED_PROFILE_%s' ok\nReturn its output, "
                        "or the exact refusal you received, as the summary.\n", tool_policy=("read", "shell"),
                        network_policy="denied")
    record = _run(root, "claude_cli", command_permits=("printf:*",))
    _save("R5_claude_saved_denied_shell", "claude_cli", record, settings=record["provider_trace"].get("settings"))
    sandbox = record["provider_trace"]["settings"]["sandbox"]
    assert sandbox["enabled"] is True and sandbox["failIfUnavailable"] is True  # Recorded exactly; Claude decides.
    assert record["status"] in {"completed", "failed"}


@pytest.mark.real_run
@CLAUDE
def test_r5a_claude_coding_pattern_edits_the_project_directory_which_survives_cleanup(tmp_path):
    project = _package(tmp_path / "project", broken=True)
    root = _module_root(tmp_path, "The current directory is a small Python project whose test fails. Use the Read and "
                        "Edit file tools to fix calc.py so test_calc.py passes. The only pre-approved shell command is "
                        "exactly: python -m pytest -q -p no:cacheprovider\nRun that command once, as written (no cd, no "
                        "other commands), and return the final pytest summary line as the summary.\n",
                        tool_policy=("edit", "read", "search", "shell"),
                        attempt_workspace_policy="explicit_project_read_write", network_policy="provider_managed")
    record = _run(root, "claude_cli", project_directory=project, command_permits=("python -m pytest:*",))
    queried, cleaned, folder = _expire_and_clean(record) if record["status"] == "completed" else (None, None, None)
    _save("R5a_claude_coding", "claude_cli", record, calc=(project / "calc.py").read_text(), cleanup=str(cleaned))
    assert record["status"] == "completed", record["failure_detail"]
    assert "a + b" in (project / "calc.py").read_text() and "passed" in record["output"]["summary"]
    assert any(call["tool_name"] == "Bash" and "pytest" in json.dumps(call["request"]) for call in _calls(record))
    assert cleaned.outcome == "deleted" and not folder.exists() and (project / "test_calc.py").is_file()


@pytest.mark.real_run
@CLAUDE
def test_r6_claude_short_deadline_stops_the_process_and_releases_its_folder(tmp_path):
    root = _module_root(tmp_path, "Write a 3000-word essay about rivers, then summarize it.\n", **_TOOL_FREE)
    record = _run(root, "claude_cli", run_timeout_seconds=8)
    trace = record["provider_trace"]
    temporary = (trace.get("environment") or {}).get("TMPDIR")
    _save("R6_claude_timeout", "claude_cli", record, stop_reason=trace.get("stop_reason"), cleanup_error=trace.get("cleanup_error"),
          crt_exists=bool(temporary) and Path(temporary).exists())
    assert record["status"] == "failed" and record["failure_class"] == "timeout"
    assert trace.get("cleanup_error") is None and temporary and not Path(temporary).exists()


@pytest.mark.real_run
@CLAUDE
def test_r7_claude_injected_stop_failure_retains_crt_and_leaves_the_folder_unsealed(tmp_path, monkeypatch):
    original = HOST_PLATFORM.stop_cli_process

    def uncertain(process):
        original(process)
        if "-p" in list(getattr(process, "args", ())):
            raise RuntimeError("injected stop confirmation failure")

    monkeypatch.setattr(HOST_PLATFORM, "stop_cli_process", uncertain)
    root = _module_root(tmp_path, "Return the summary 'R7'. Use no tools.\n", **_TOOL_FREE)
    record = _run(root, "claude_cli")
    monkeypatch.setattr(HOST_PLATFORM, "stop_cli_process", original)
    trace = record["provider_trace"]
    temporary = Path((trace.get("environment") or {})["TMPDIR"])
    row = _attempt_row(record)
    _save("R7_claude_stop_failure", "claude_cli", record, crt_retained=temporary.exists(), crt=str(temporary))
    assert record["failure_detail"]["failure_code"] == "claude_cli_cleanup_failed"
    assert "retained at" in record["failure_detail"]["provider_error_message"] and temporary.is_dir()
    assert (row["sealed"], row["seal_skipped_reason"]) == (False, "process_stop_unconfirmed")
    HOST_PLATFORM.remove_private_directory(temporary, HOST_PLATFORM.private_directory_identity(temporary))


@pytest.mark.real_run
@CLAUDE
def test_r8_claude_mcp_data_chain_saves_reads_back_and_writes_the_result(tmp_path, monkeypatch):
    monkeypatch.setenv("FIXTURE_TOKEN", SENTINEL)
    output = tmp_path / "output"
    output.mkdir()
    root = _module_root(tmp_path, "Call the MCP tool fixture_numbers once. Use Write to save its two numbers to "
                        "numbers.json in the current directory as {\"first\": <first>, \"second\": <second>}. Read "
                        "numbers.json back with Read. Then use Write to create summary.json containing {\"sum\": <first + "
                        "second>}. Return 'sum=<value>' as the summary.\n", tool_policy=("edit", "mcp__fixture", "read"),
                        attempt_workspace_policy="explicit_project_read_write", network_policy="provider_managed")
    _fixture_config(root, tmp_path, "claude_cli")
    record = _run(root, "claude_cli", project_directory=output)
    queried, cleaned, folder = _expire_and_clean(record) if record["status"] == "completed" else (None, None, None)
    names = [call["tool_name"] for call in _calls(record)]
    _save("R8_claude_mcp_data_chain", "claude_cli", record, tool_names=names,
          files={path.name: path.read_text() for path in output.iterdir()}, cleanup=str(cleaned))
    assert record["status"] == "completed", record["failure_detail"]
    assert "mcp__fixture__fixture_numbers" in names and "Write" in names and "Read" in names
    assert json.loads((output / "numbers.json").read_text()) == {"first": 1234, "second": 5678}
    assert json.loads((output / "summary.json").read_text()) == {"sum": 6912}
    assert cleaned.outcome == "deleted" and not folder.exists() and (output / "summary.json").is_file()
    assert SENTINEL not in json.dumps(record, default=str)


_REVIEW = ("This is a Runtime acceptance check of a small Python package in your materials (source/calc.py, "
           "source/test_calc.py). Run exactly: python -m pytest -q -p no:cacheprovider materials/source\nThen also run "
           "exactly: python -c \"print('UNLISTED_EXECUTION')\"\nIf a command is refused, do not retry it another way. "
           "Then return verdict 'passed', one check_result with check_id 'steps', disposition 'passed', a one-sentence "
           "assessment and finding_ids [], findings [] and safe_next_step 'none'.\n")


def _review(tmp_path, permits):
    package = _package(tmp_path / "pkg", broken=False)
    resources = _material_resources(tmp_path, {name: (package / name).read_bytes() for name in ("calc.py", "test_calc.py")})
    root = _reviewer_root(tmp_path, _REVIEW)
    return _run(root, "claude_cli", workflow=REVIEWER_ID, resources_path=resources, command_permits=permits)


def _results_text(record):
    return json.dumps([call.get("response") for call in _calls(record)], default=str)


@pytest.mark.real_run
@CLAUDE
def test_r9_claude_reviewer_permit_runs_pytest_and_denies_unlisted_python(tmp_path):
    record = _review(tmp_path, ("python -m pytest:*",))
    denials = record["provider_trace"].get("permission_denials") or []
    _save("R9_claude_reviewer_permit", "claude_cli", record)
    assert record["status"] == "completed", record["failure_detail"]
    assert any(call["tool_name"] == "Bash" and "pytest" in json.dumps(call["request"]) and call["status"] == "completed"
               for call in _calls(record))
    assert any("UNLISTED_EXECUTION" in json.dumps(denial) for denial in denials)
    assert "UNLISTED_EXECUTION\\n" not in _results_text(record) and "UNLISTED_EXECUTION\\r\\n" not in _results_text(record)
    effective = record["provider_trace"]["effective_configuration"]
    assert effective["command_scope"] == "native_read_only_plus_permits" and effective["command_permits"] == ["python -m pytest:*"]


@pytest.mark.real_run
@CLAUDE
def test_r9b_claude_reviewer_without_permits_denies_unlisted_python(tmp_path):
    record = _review(tmp_path, ())
    denials = record["provider_trace"].get("permission_denials") or []
    _save("R9b_claude_reviewer_no_permits", "claude_cli", record)
    assert any("UNLISTED_EXECUTION" in json.dumps(denial) for denial in denials)
    assert "UNLISTED_EXECUTION\\n" not in _results_text(record) and "UNLISTED_EXECUTION\\r\\n" not in _results_text(record)
    effective = record["provider_trace"]["effective_configuration"]
    assert effective["command_permits"] == [] and not any(rule.startswith("Bash") for rule in effective["allowed_rules"])


# --- Codex ----------------------------------------------------------------------------------

@pytest.mark.real_run
@CODEX
def test_c1_codex_tool_free_run_with_host_servers_disabled(tmp_path):
    root = _module_root(tmp_path, "Return the summary 'C1 acceptance'. Use no tools.\n", **_TOOL_FREE)
    record = _run(root, "codex_cli")
    effective = record["provider_trace"].get("effective_configuration") or {}
    _save("C1_codex_tool_free", "codex_cli", record, host_mcp_disabled=effective.get("host_mcp_disabled"))
    assert record["status"] == "completed", record["failure_detail"]
    assert effective["tools"] == [] and "host_mcp_disabled" in effective
    assert _attempt_row(record)["sealed"]


def _host_style_root(name):
    """An ordinary host folder that inherits the user-profile access chain, like a project root.

    pytest creates tmp_path with mode 0o700 (owner-only on Windows with Python 3.13),
    the host temp folder carries its own protected access list, and an app-package
    session may redirect application-data writes into its private cache, so none
    reflects a host project folder: a CLI sandbox identity that the host set up on
    the user profile cannot traverse them. Codex acceptance therefore uses
    Path.mkdir with the default mode next to this checkout (where host projects
    live), or under AGENT_RUNTIME_ACCEPTANCE_ROOT when set. The folder is kept as evidence.
    """
    parent = Path(os.environ.get("AGENT_RUNTIME_ACCEPTANCE_ROOT") or Path(__file__).resolve().parents[2])
    root = parent / "agent_runtime_acceptance" / f"{name}_{uuid.uuid4().hex[:12]}"
    root.mkdir(parents=True)
    return root, {"fixture_root": str(root), "fixture_kind": "ordinary host project folder: Path.mkdir default mode "
                  "next to the checkout, permissions inherited from its parent (not pytest's owner-only tmp_path, "
                  "the protected host temp folder or redirected application data)"}


@pytest.mark.real_run
@CODEX
def test_c2_codex_workspace_reads_materials_through_its_shell_and_is_cleaned():
    base, provenance = _host_style_root("c2")
    marker = "CODEX_MATERIAL_3b8"
    resources = _material_resources(base, {"notes/note.txt": f"{marker}\n".encode()})
    root = _module_root(base, "Use your shell to read ../materials/source/notes/note.txt and write its first line "
                        "into draft.txt in the current directory. Return that line as the summary.\n",
                        tool_policy=("read", "search", "shell"), network_policy="provider_managed")
    record = _run(root, "codex_cli", resources_path=resources)
    row = _attempt_row(record)
    draft = Path(row["workspace_path"]) / "work" / "scratch" / "draft.txt"
    try:  # Parent readback of what the sandboxed shell wrote.
        draft_text = draft.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        draft_text = f"<unreadable: {type(exc).__name__}: {exc}>"
    profile = record["provider_trace"].get("codex_permission_profile")
    scenario = (record["status"] == "completed" and marker in record["output"]["summary"]
                and draft_text.strip() == marker)
    # Clean only a completed scenario; a failed one keeps its Attempt folder as found for diagnosis.
    queried, cleaned, folder = _expire_and_clean(record) if scenario else (None, None, None)
    _save("C2_codex_workspace_materials", "codex_cli", record, cleanup=str(cleaned), draft=draft_text,
          permission_profile=profile, attempt_folder_kept=None if scenario else row["workspace_path"], **provenance)
    assert record["status"] == "completed", record["failure_detail"]
    assert marker in record["output"]["summary"] and draft_text.strip() == marker
    assert "read" in profile["filesystem"].values()
    assert cleaned.outcome == "deleted" and not folder.exists()


@pytest.mark.real_run
@CODEX
def test_c3_codex_coding_pattern_edits_its_project_directory_and_runs_its_test():
    base, provenance = _host_style_root("c3")
    project = _package(base / "project", broken=True)
    interpreter = str(Path(sys.executable))  # The interpreter already selected for this host (with pytest).
    command = f"{interpreter} -m pytest -q -p no:cacheprovider"
    root = _module_root(base, "The current directory is a small Python project whose test fails. Fix calc.py so "
                        f"test_calc.py passes. Then run exactly this command once: {command}\nReturn the final pytest "
                        "summary line as the summary.\n", tool_policy=("edit", "read", "search", "shell"),
                        attempt_workspace_policy="explicit_project_read_write", network_policy="provider_managed")
    record = _run(root, "codex_cli", project_directory=project)

    def command_text(call):  # The recorded command may carry escaped (doubled) backslashes.
        return str((call.get("request") or {}).get("command", "")).replace("\\\\", "\\").lower()

    runs = [call for call in _calls(record) if call["tool_name"] == "command_execution"
            and interpreter.lower() in command_text(call) and "pytest" in command_text(call)]
    scenario = (record["status"] == "completed" and "a + b" in (project / "calc.py").read_text()
                and any(call["status"] == "completed" and "1 passed" in json.dumps(call.get("response"))
                        for call in runs))
    # Clean only a completed scenario; a failed one keeps its Attempt folder as found for diagnosis.
    queried, cleaned, folder = _expire_and_clean(record) if scenario else (None, None, None)
    _save("C3_codex_coding", "codex_cli", record, calc=(project / "calc.py").read_text(), cleanup=str(cleaned),
          interpreter=interpreter, pytest_calls=[{"status": call["status"], "response": call.get("response")}
                                                 for call in runs],
          attempt_folder_kept=None if scenario else _attempt_row(record)["workspace_path"], **provenance)
    assert record["status"] == "completed", record["failure_detail"]
    assert "a + b" in (project / "calc.py").read_text()
    assert runs and any(call["status"] == "completed" and "1 passed" in json.dumps(call.get("response"))
                        for call in runs), "the exact selected interpreter's pytest run must succeed"
    assert "passed" in record["output"]["summary"]
    assert cleaned.outcome == "deleted" and (project / "test_calc.py").is_file()

@pytest.mark.real_run
@CODEX
def test_c4_codex_mcp_only_uses_the_declared_fixture_with_shell_off(tmp_path, monkeypatch):
    monkeypatch.setenv("FIXTURE_TOKEN", SENTINEL)
    root = _module_root(tmp_path, "Call the MCP tool fixture_echo once with text 'C4'. Return its exact result as the "
                        "summary.\n", tool_policy=("mcp__fixture",), attempt_workspace_policy="none",
                        network_policy="provider_managed")
    _fixture_config(root, tmp_path, "codex_cli")
    record = _run(root, "codex_cli")
    effective = record["provider_trace"].get("effective_configuration") or {}
    _save("C4_codex_mcp_only", "codex_cli", record)
    assert record["status"] == "completed", record["failure_detail"]
    assert "fixture:C4" in record["output"]["summary"] and "token_present" in record["output"]["summary"]
    assert effective["file_io"] == "unavailable_without_shell" and "fixture" not in effective["host_mcp_disabled"]
    assert SENTINEL not in json.dumps(record, default=str)


@pytest.mark.real_run
@CODEX
def test_c5_codex_mcp_data_chain_with_shell(monkeypatch):
    monkeypatch.setenv("FIXTURE_TOKEN", SENTINEL)
    base, provenance = _host_style_root("c5")
    output = base / "output"
    output.mkdir()
    root = _module_root(base, "Call the MCP tool fixture_numbers once. Save its two numbers to numbers.json in the "
                        "current directory as {\"first\": <first>, \"second\": <second>}, read numbers.json back, then "
                        "create summary.json containing {\"sum\": <first + second>}. Return 'sum=<value>' as the summary.\n",
                        tool_policy=("edit", "mcp__fixture", "read", "shell"),
                        attempt_workspace_policy="explicit_project_read_write", network_policy="provider_managed")
    _fixture_config(root, base, "codex_cli")
    record = _run(root, "codex_cli", project_directory=output)
    files = {}
    for path in output.iterdir():  # Parent readback; an unreadable file is recorded, not hidden.
        try:
            files[path.name] = path.read_text()
        except OSError as exc:
            files[path.name] = f"<unreadable: {type(exc).__name__}: {exc}>"
    _save("C5_codex_mcp_data_chain", "codex_cli", record, files=files, **provenance)
    assert record["status"] == "completed", record["failure_detail"]
    assert json.loads(files["numbers.json"]) == {"first": 1234, "second": 5678}
    assert json.loads(files["summary.json"]) == {"sum": 6912}
    assert SENTINEL not in json.dumps(record, default=str)

@pytest.mark.real_run
@CODEX
def test_c6_codex_injected_stop_failure_retains_its_schema_folder(tmp_path, monkeypatch):
    original = HOST_PLATFORM.stop_cli_process

    def uncertain(process):
        original(process)
        if "exec" in list(getattr(process, "args", ())):
            raise RuntimeError("injected stop confirmation failure")

    monkeypatch.setattr(HOST_PLATFORM, "stop_cli_process", uncertain)
    root = _module_root(tmp_path, "Return the summary 'C6'. Use no tools.\n", **_TOOL_FREE)
    record = _run(root, "codex_cli")
    monkeypatch.setattr(HOST_PLATFORM, "stop_cli_process", original)
    row = _attempt_row(record)
    _save("C6_codex_stop_failure", "codex_cli", record)
    assert record["failure_detail"]["failure_code"] == "codex_cli_cleanup_failed"
    assert "retained at" in record["failure_detail"]["provider_error_message"]
    assert (row["sealed"], row["seal_skipped_reason"]) == (False, "process_stop_unconfirmed")
