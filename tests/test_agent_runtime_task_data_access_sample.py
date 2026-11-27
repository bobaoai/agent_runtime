"""The registration runbook's task-owned data access sample, run as documented.

The block between the sample's anchor and its PowerShell pipe is executed with the
documented arguments. Only the Provider program is a named substitute: a Claude
stand-in plays the Agent. It runs in the project directory Runtime gives the native
project call and saves and reads rows through that project's own price_store.py as
real child processes of the CLI's environment. Runtime adds no database setting,
section or command; the sample's own code-owned checks decide the result.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import sys
import tempfile
import uuid

import pytest

from agent_runtime.invocation.invocation_local_resource_preparation import INVOCATION_LOCATIONS_HEADING
from test_agent_runtime_claude_native_tools import SYNTHETIC_CLAUDE_HELP, _scripted_cli

_RUNBOOK = Path(__file__).resolve().parents[1] / "docs" / "agent_runtime_registration_runbook.md"
_ROWS = [{"price_date": "2026-11-16", "close": "101.250000", "source_record": {"Date": "2026-11-16", "Price": 101.25}},
         {"price_date": "2026-11-17", "close": "102.500000", "source_record": {"Date": "2026-11-17", "Price": 102.5}}]

# The Agent stand-in: reports the MCP call, then saves and reads back through the project's own method.
_AGENT = r'''
import json, os, shutil, subprocess, sys
config = json.load(open(CONFIG, encoding="utf-8"))
args = sys.argv[1:]
if args == ["--version"]:
    print("2.1.999 (stand-in)"); sys.exit(0)
if args == ["--help"]:
    print(HELP); sys.exit(0)
stdin = sys.stdin.buffer.read().decode("utf-8")
python = shutil.which("python", path=os.environ["PATH"])
def project_method(code, *arguments):
    run = subprocess.run([python, "-c", "import sys; sys.path.insert(0, '.')\n" + code, *arguments],
                         capture_output=True, text=True, cwd=os.getcwd(), stdin=subprocess.DEVNULL, timeout=60)
    assert run.returncode == 0, run.stderr
    return run.stdout
written = int(project_method("import json, price_store; print(price_store.save_prices(sys.argv[1], "
                             "json.loads(sys.argv[2]), sys.argv[3]))", "AAPL US Equity", json.dumps(config["rows"]),
                             config["source_tool"]))
readback = json.loads(project_method("import json, price_store; print(json.dumps(price_store.read_prices("
                                     "'AAPL US Equity', '2026-11-16', '2026-11-20')))"))
with open(config["facts"], "w", encoding="utf-8") as stream:
    json.dump({"cwd": os.getcwd(), "stdin": stdin, "instructions": sorted(
        name for name in ("CLAUDE.md", "AGENTS.md") if os.path.isfile(name))}, stream)
model = args[args.index("--model") + 1]
def use(identity, name, arguments, result):
    return [{"type": "assistant", "message": {"model": model, "content": [
                {"type": "tool_use", "id": identity, "name": name, "input": arguments}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": identity, "is_error": False, "content": result}]}}]
events = [{"type": "system", "subtype": "init", "model": model, "permissionMode": "dontAsk", "tools": [],
           "skills": [], "plugins": [], "slash_commands": [], "mcp_servers": []}]
if config["mcp_call"]:
    events += use("m1", "mcp__dymon-mcp__equity__v1_get_pricing", {"ticker": "AAPL US Equity"},
                  json.dumps([row["source_record"] for row in config["rows"]]))
else:  # Shell-only work that claims a tool name: the documented check must not accept it.
    events += use("f1", "Bash", {"command": "python fetch_prices.py"},
                  json.dumps([row["source_record"] for row in config["rows"]]))
events += use("s1", "Bash", {"command": "python save_prices.py"}, str(written))
events += use("r1", "Bash", {"command": "python read_prices.py"}, json.dumps(readback))
answer = config["answer"] if config["answer"] is not None else [
    {"price_date": row["price_date"], "close": row["close"]} for row in readback]
output = {"mcp_tool": config["mcp_tool"], "rows_written": written, "readback": answer}
events.append({"type": "result", "subtype": "success", "is_error": False, "structured_output": output,
               "modelUsage": {model: {"canonicalModel": model, "outputTokens": 3}},
               "usage": {"input_tokens": 7, "output_tokens": 3, "cache_read_input_tokens": 0,
                         "cache_creation_input_tokens": 0}})
for event in events:
    print(json.dumps(event))
'''


@pytest.fixture
def short_root():
    """Windows keeps 260-character paths here; pytest's tmp_path is too deep for nested Attempt folders."""
    root = Path(tempfile.gettempdir()) / f"ar data {uuid.uuid4().hex[:6]}"
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _documented_sample() -> tuple[str, list[str]]:
    """The Python the runbook pipes to the interpreter, and the PowerShell variables it passes, in order."""
    body = _RUNBOOK.read_text(encoding="utf-8")
    start = body.index('<a id="task-data-access-example"></a>')
    end = body.index("'@ | & $Python - ", start)
    block = body[start:end]
    line = body[end:body.index("\n", end)]
    return block[block.index("@'\n") + 3:], line.split(" - ", 1)[1].split()


def _documented_functions():
    """The sample's own tool_name and completed_mcp_calls functions, taken from the documented block and run alone."""
    script, _ = _documented_sample()
    nodes = [node for node in ast.parse(script).body
             if isinstance(node, ast.FunctionDef) and node.name in {"tool_name", "completed_mcp_calls"}]
    assert [node.name for node in nodes] == ["tool_name", "completed_mcp_calls"]
    namespace = {}
    module = ast.fix_missing_locations(ast.Module(body=[ast.Import(names=[ast.alias(name="re")]), *nodes],
                                                  type_ignores=[]))
    exec(compile(module, "runbook:checks", "exec"), namespace)
    return namespace["tool_name"], namespace["completed_mcp_calls"]


@pytest.mark.deterministic
@pytest.mark.parametrize("reported,logged,matches", [
    # Codex reports the server-qualified name and logs the bare tool; Claude logs the full mcp__<server>__ name.
    ("mcp__dymon_mcp__equity__v1_get_pricing", "equity__v1_get_pricing", True),
    ("equity__v1_get_pricing", "mcp__dymon-mcp__equity__v1_get_pricing", True),
    ("equity__v1_get_pricing", "equity__v1_get_pricing", True),
    # The family component stays part of the name; other tools, empty and missing names never match.
    ("v1_get_pricing", "equity__v1_get_pricing", False),
    ("equity__v1_get_eod", "mcp__dymon-mcp__equity__v1_get_pricing", False),
    ("mcp__dymon_mcp__", "mcp__dymon-mcp__equity__v1_get_pricing", False),
    ("", "equity__v1_get_pricing", False),
    ("equity__v1_get_pricing", None, False),
])
def test_documented_sample_matches_mcp_tool_names_exactly(reported, logged, matches):
    tool_name, completed_mcp_calls = _documented_functions()
    assert (bool(tool_name(reported)) and tool_name(logged) == tool_name(reported)) is matches
    assert bool(completed_mcp_calls([{"tool_name": logged, "status": "completed"}], reported)) is matches


@pytest.mark.deterministic
@pytest.mark.parametrize("calls", [
    # Claude: only its Shell ran; Codex: only command_execution items ran. Neither is the task's MCP tool,
    # whatever the Agent reports as mcp_tool.
    [{"tool_name": "Bash", "status": "completed", "request": {"command": "python fetch_prices.py"}}],
    [{"tool_name": "command_execution", "status": "completed", "request": {"command": "python fetch_prices.py"}}],
    # The task's tool was requested but did not complete.
    [{"tool_name": "mcp__dymon-mcp__equity__v1_get_pricing", "status": "failed"}],
    [],
])
def test_documented_mcp_check_rejects_runs_without_a_completed_call_of_the_task_tool(calls):
    _, completed_mcp_calls = _documented_functions()
    assert completed_mcp_calls(calls, "equity__v1_get_pricing") == []


@pytest.mark.fake_run
@pytest.mark.parametrize("case", ["matching", "wrong_answer", "shell_only"])
def test_documented_sample_uses_the_project_method_and_its_checks_decide(tmp_path, short_root, monkeypatch, capsys,
                                                                       case):
    script, variables = _documented_sample()
    assert variables == ["$Root", "$WorkDir", "$Transport", "$Model", "$Effort", "$Connection", "$Tool",
                         "$Security", "$Start", "$End"]
    answer_matches = case != "wrong_answer"
    answer = None if answer_matches else [{"price_date": "2026-11-16", "close": "101.25"},
                                          {"price_date": "2026-11-17", "close": "999"}]
    # A shell-only run names its shell as the tool everywhere it can: answer and stored label.
    reported = "Bash" if case == "shell_only" else "equity__v1_get_pricing"
    config = {"rows": _ROWS, "answer": answer, "mcp_tool": reported, "source_tool": reported,
              "mcp_call": case != "shell_only", "facts": str(tmp_path / "facts.json")}
    (tmp_path / "agent.json").write_text(json.dumps(config), encoding="utf-8")
    program = _scripted_cli(tmp_path / "bin" / "claude", (
        f"CONFIG = {str(tmp_path / 'agent.json')!r}\nHELP = {SYNTHETIC_CLAUDE_HELP!r}\n") + _AGENT, monkeypatch)
    donor = short_root / "donor"
    (donor / ".runtime").mkdir(parents=True)
    (donor / ".runtime" / "config.json").write_text(json.dumps({
        "provider_cli_paths": {"claude_cli": str(program)},
        "mcp_servers": {"claude_cli": {"dymon-mcp": {"config": {"type": "http",
                                                                 "url": "https://mcp.example.invalid/mcp"}}}}}),
        encoding="utf-8")
    before = (donor / ".runtime" / "config.json").read_bytes()
    monkeypatch.setattr(sys, "argv", ["-", str(donor), str(short_root / "work"), "claude_cli", "claude-opus-5-5",
                                      "high", "dymon-mcp", "equity__v1_get_pricing", "AAPL US Equity", "2026-11-16",
                                      "2026-11-20"])
    if case == "matching":
        exec(compile(script, "runbook:task-data-access-example", "exec"), {"__name__": "__main__"})
    else:
        with pytest.raises(SystemExit, match="a check failed"):
            exec(compile(script, "runbook:task-data-access-example", "exec"), {"__name__": "__main__"})
    printed = capsys.readouterr().out
    checks = json.loads(printed[printed.index("== checks\n") + len("== checks\n"):].split("\n== ")[0])
    assert checks == {"mcp_tool_called": case != "shell_only", "rows_stored": True,
                      "source_tool_kept": case != "shell_only", "agent_readback_matches_stored": answer_matches}
    (run,) = (short_root / "work").iterdir()
    facts = json.loads((tmp_path / "facts.json").read_text(encoding="utf-8"))
    # The native project call ran in the task's project, which brings its method and instructions.
    assert Path(facts["cwd"]) == run / "project" and facts["instructions"] == ["AGENTS.md", "CLAUDE.md"]
    assert (run / "project" / "data" / "prices.sqlite3").is_file()
    # Runtime added only the ordinary location section to stdin and recorded no data access of its own.
    assert facts["stdin"].startswith(INVOCATION_LOCATIONS_HEADING) and "database" not in facts["stdin"].lower()
    record = json.loads((run / "record.json").read_text(encoding="utf-8"))
    configuration = record["provider_trace"]["effective_configuration"]
    assert configuration["native_project"] is True and not any("database" in key for key in configuration)
    # Only the donor's CLI path and the one connection reach the new host root; the donor is unchanged.
    host_config = json.loads((run / "host" / ".runtime" / "config.json").read_text(encoding="utf-8"))
    assert set(host_config) == {"attempt_workspace_root", "mcp_servers", "provider_cli_paths"}
    assert (donor / ".runtime" / "config.json").read_bytes() == before
