"""Setup and execution share a Provider-scoped host environment; probes are named substitutes."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from agent_runtime import check_task, run_task, setup
from agent_runtime.call_inputs import CallValidationError, prepare_inputs, resolve_startup
from agent_runtime.definitions import json_bytes
from test_runtime import task


@pytest.mark.parametrize("transport,provider,flag", [
    ("claude_cli", "claude", "--claude-path"), ("codex_cli", "codex", "--codex-path"),
    ("antigravity_cli", "antigravity", "--antigravity-path"),
])
def test_all_setup_probes_filter_parent_secrets_and_match_startup(tmp_path, task, monkeypatch, capsys, transport, provider, flag):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-account"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-account"))
    secrets = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CODEX_API_KEY", "ELSAI_EVAL_KEY")
    for name in secrets:
        monkeypatch.setenv(name, "SYNTHETIC_NOT_A_REAL_KEY")
    probes = []
    def probe(**kwargs):
        probes.append(kwargs)
        args = kwargs["argv"][1:]
        if args == ["auth", "status", "--json"]:
            # Deliberately emulate API-key login so a full-environment probe gives a false positive.
            logged = "ANTHROPIC_API_KEY" in kwargs["environment"]
            return subprocess.CompletedProcess(args, 0 if logged else 1, json.dumps({"loggedIn": logged}), "")
        if args == ["login", "status"]:
            return subprocess.CompletedProcess(args, 0 if "CODEX_API_KEY" in kwargs["environment"] else 1, "", "")
        if args[:2] == ["mcp", "get"]:
            return subprocess.CompletedProcess(args, 0, json.dumps({"name": "data", "enabled": True,
                "transport": {"type": "streamable_http", "url": "https://example.invalid/mcp"}}), "")
        return subprocess.CompletedProcess(args, 0, "synthetic-cli-version", "")
    monkeypatch.setattr(setup, "run_cli_process", probe)
    root = tmp_path / "host"
    extra = ["--mcp", "data"] if transport == "codex_cli" else []
    code = setup.main(["--root", str(root), "--provider", provider, flag, sys.executable, *extra])
    report = json.loads(capsys.readouterr().out)
    assert code == (0 if transport == "antigravity_cli" else 1)
    if transport != "antigravity_cli":
        assert report["providers"][transport]["login"] == "not_logged_in" and report["missing"]
    startup = resolve_startup(prepare_inputs(root, task, {}, transport=transport, model="test", effort="low", cli_path=sys.executable))
    assert probes
    for call in probes:
        assert not set(secrets).intersection(call["environment"])
        assert call["environment"] == startup["environment"]
        assert ("CLAUDE_CONFIG_DIR" in call["environment"]) is (transport == "claude_cli")
        assert ("CODEX_HOME" in call["environment"]) is (transport == "codex_cli")
    if transport == "codex_cli":
        assert any(call["argv"][1:3] == ["mcp", "get"] for call in probes)


@pytest.mark.parametrize("value", ["", "  ", "relative-codex", "C:relative-codex"])
def test_codex_account_validation_is_shared_before_probes_or_run(tmp_path, task, monkeypatch, capsys, value):
    monkeypatch.setenv("CODEX_HOME", value)
    def forbidden(**kwargs):
        pytest.fail("invalid account binding reached a Provider")
    monkeypatch.setattr(setup, "run_cli_process", forbidden)
    root = tmp_path / "host"
    assert setup.main(["--root", str(root), "--provider", "codex", "--codex-path", sys.executable]) == 1
    assert json.loads(capsys.readouterr().out)["changed_paths"] == []
    args = dict(transport="codex_cli", model="test", effort="low", cli_path=sys.executable)
    report = check_task(root, task, {}, **args)
    assert not report["valid"] and report["errors"][0]["field"] == "/config/CODEX_HOME"
    assert not root.exists()
    with pytest.raises(CallValidationError) as error:
        run_task(root, task, {}, **args, process_runner=forbidden)
    assert error.value.field == "/config/CODEX_HOME"
    assert not (root / ".runtime/runs").exists()


def test_setup_codex_default_home_matches_fresh_startup(tmp_path, task, monkeypatch, capsys):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    probes = []
    def probe(**kwargs):
        probes.append(kwargs)
        return subprocess.CompletedProcess(kwargs["argv"], 0, "synthetic-cli-version", "")
    monkeypatch.setattr(setup, "run_cli_process", probe)
    root = tmp_path / "host"
    assert setup.main(["--root", str(root), "--provider", "codex", "--codex-path", sys.executable]) == 0
    capsys.readouterr()
    startup = resolve_startup(prepare_inputs(root, task, {}, transport="codex_cli", model="test", effort="low", cli_path=sys.executable))
    assert all(call["environment"].get("CODEX_HOME") == str(Path.home() / ".codex") for call in probes)
    assert all(call["environment"] == startup["environment"] for call in probes)


@pytest.mark.parametrize("entry", ["native", "legacy"])
def test_task_database_variable_cannot_reuse_claude_host_binding(tmp_path, monkeypatch, entry):
    from agent_runtime.task_store import open_task_store, PostgresTaskDefinitionStore
    from agent_runtime.legacy import load_postgres_task
    import psycopg
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "postgresql://synthetic-canary@127.0.0.1/db")
    (tmp_path / ".runtime").mkdir()
    (tmp_path / ".runtime/config.json").write_bytes(json_bytes({"release_stores": {"shared": {
        "database_url_env": "CLAUDE_CONFIG_DIR", "schema": "definitions"}}}))
    def forbidden(*args, **kwargs):
        pytest.fail("unsafe database binding reached DSN construction or connection")
    monkeypatch.setattr(PostgresTaskDefinitionStore, "from_dsn", forbidden)
    monkeypatch.setattr(psycopg, "connect", forbidden)
    with pytest.raises(ValueError, match="must not be forwarded"):
        if entry == "native":
            open_task_store(tmp_path, "shared")
        else:
            load_postgres_task(tmp_path, {"release_store": "shared", "workflow_release_sha256": "0" * 64})
