"""R-22: installed candidate, authenticated native CLI, and OS-observed business environment."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

import psutil
import pytest

import agent_runtime
from agent_runtime import TaskDefinition, check_task, register_task, run_task
from agent_runtime.call_inputs import prepare_inputs, resolve_startup
from agent_runtime.definitions import json_bytes
from helpers import assert_completed_record, fresh_nonce


@pytest.mark.real_smoke
@pytest.mark.parametrize("entry", ["api", "cli_entry"])
@pytest.mark.parametrize("transport", ["claude_cli", "codex_cli"])
def test_r22_selected_business_values_reach_the_real_cli_process(tmp_path, provider_config, evidence_recorder, monkeypatch, transport, entry):
    cfg = provider_config(transport)
    installed_root = os.environ.get("AGENT_RUNTIME_EXPECT_PACKAGE_ROOT")
    if installed_root:
        assert Path(agent_runtime.__file__).resolve().is_relative_to(Path(installed_root).resolve())
    if entry == "cli_entry" and not installed_root:
        pytest.skip("unverified: installed candidate console entrypoints were not supplied")
    if transport == "codex_cli":
        # Explicit test binding, shared by the auth probe and invocation; no account/home fallback.
        monkeypatch.setenv("CODEX_HOME", str(Path.home() / ".codex"))
    nonce = fresh_nonce("env")
    secret = fresh_nonce("business_canary")
    values = {"RUNTIME_TEST_REGION": "1", "RUNTIME_TEST_SECRET": secret, "RUNTIME_TEST_EMPTY": "",
              "RUNTIME_TEST_LITERAL": "研究 APAC $X=${NO_EXPAND}\n=a"}
    monkeypatch.setenv("RUNTIME_TEST_UNSELECTED", "not-forwarded")
    task = TaskDefinition("real_business_environment", "v1", "Return input.nonce unchanged as nonce.",
        {"type": "object", "properties": {"nonce": {"type": "string"}}, "required": ["nonce"], "additionalProperties": False},
        {"type": "object", "properties": {"nonce": {"type": "string"}}, "required": ["nonce"], "additionalProperties": False})
    root = tmp_path / "host"
    options = dict(transport=transport, model=cfg.model, effort=cfg.effort, timeout=120,
                   cli_path=str(cfg.program), agent_environment=values)
    # Runtime's own harness derives the exact account/home environment. It does not
    # count validation as login: the native login status command must succeed below.
    startup = resolve_startup(prepare_inputs(root, task, {"nonce": nonce}, **options))
    auth_args = [str(cfg.program), *( ["auth", "status", "--json"] if transport == "claude_cli" else ["login", "status"] )]
    auth = subprocess.run(auth_args, cwd=tmp_path, env=startup["environment"], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert auth.returncode == 0, f"native login gate failed for {transport}; no model invocation"
    if transport == "claude_cli":
        assert json.loads(auth.stdout).get("loggedIn") is True, "native login was not confirmed; no model invocation"
    report = check_task(root, task, {"nonce": nonce}, **options)
    assert report["valid"] is True and report["errors"] == []
    assert not root.exists()
    observed, errors = [], []
    def observe_pid(pid):
        try:
            environment = psutil.Process(pid).environ()
            observed.append({"pid": pid, "matches": {name: environment.get(name) == value for name, value in values.items()},
                "unselected_absent": "RUNTIME_TEST_UNSELECTED" not in environment})
        except (psutil.Error, OSError) as exc:
            errors.append(type(exc).__name__)
    if entry == "api":
        def observe(snapshot):
            if snapshot.update_trigger == "process_started":
                observe_pid(snapshot.process_id)
        record = run_task(root, task, {"nonce": nonce}, **options, progress_observer=observe)
    else:
        scripts = Path(installed_root).parents[1] / "Scripts"
        selected = register_task(root, task)["selection"]
        selection = tmp_path / "selection.json"; selection.write_bytes(json_bytes(selected))
        payload = tmp_path / "input.json"; payload.write_bytes(json_bytes({"nonce": nonce}))
        argv = [str(scripts / "agent-runtime-test-run.exe"), "--root", str(root), "--selection", str(selection),
                "--input", str(payload), "--transport", transport, "--model", cfg.model, "--effort", cfg.effort,
                "--run-timeout-seconds", "120", "--cli-path", str(cfg.program), "--progress"]
        for name in values:
            argv += ["--agent-env", name]
        parent_env = {**os.environ, **values}
        checked = subprocess.run([*argv, "--check"], cwd=tmp_path, env=parent_env, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert checked.returncode == 0 and json.loads(checked.stdout) == report
        assert not (root / ".runtime/runs").exists()
        output_path = tmp_path / "run.stdout.json"
        with output_path.open("wb") as stdout:
            process = subprocess.Popen(argv, cwd=tmp_path, env=parent_env, stdout=stdout, stderr=subprocess.PIPE, text=True, encoding="utf-8")
            stderr = []
            for line in process.stderr:
                stderr.append(line)
                match = re.match(r"runtime pid=(\d+)", line)
                if match and not observed and not errors:
                    observe_pid(int(match.group(1)))
            assert process.wait(timeout=150) == 0, "".join(stderr)
        record = json.loads(output_path.read_bytes())
    evidence_recorder("r22_" + transport + "_" + entry, record)
    assert_completed_record(record, transport=transport, requested_model=cfg.model)
    assert record["output"] == {"nonce": nonce}
    assert not errors and observed, {"errors": errors, "observations": len(observed)}
    assert all(all(item["matches"].values()) and item["unselected_absent"] for item in observed)
    assert record["environment_selection"] == report["environment_selection"]
    assert secret not in json_bytes(record).decode()
    assert len(record["launch"]["parsed"]["stdin_sha256"]) == 64
    evidence = Path(os.environ.get("AGENT_RUNTIME_REAL_EVIDENCE_DIR", str(tmp_path)))
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / ("process-environment-" + transport + "_" + entry + ".json")).write_text(json.dumps({
        "provider": transport, "login_confirmed": True, "installed_module": agent_runtime.__file__,
        "record_path": record["record_path"], "observations": observed,
        "secret_in_record": False, "source": "psutil read of the native CLI PID, not an argv substitute"}, indent=2), encoding="utf-8")


@pytest.mark.real_smoke
def test_r23_claude_keeps_explicit_account_and_git_bash_bindings(tmp_path, provider_config, evidence_recorder):
    import base64
    import sys
    cfg = provider_config("claude_cli")
    names = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH")
    bindings = {name: os.environ.get(name) for name in names}
    if not all(bindings.values()):
        pytest.skip("unverified: supply explicit account directory and Git Bash host bindings")
    assert Path(bindings["CLAUDE_CONFIG_DIR"]).is_absolute()
    assert Path(bindings["CLAUDE_CODE_GIT_BASH_PATH"]).is_file()
    package_root = os.environ.get("AGENT_RUNTIME_EXPECT_PACKAGE_ROOT")
    if not package_root:
        pytest.skip("unverified: installed package root was not supplied")
    assert Path(agent_runtime.__file__).resolve().is_relative_to(Path(package_root).resolve())
    root = tmp_path / "host"
    setup = subprocess.run([str(Path(sys.executable).parent / "agent-runtime-setup.exe"), "--root", str(root),
        "--provider", "claude", "--claude-path", str(cfg.program)], capture_output=True, text=True, encoding="utf-8", timeout=40)
    status = json.loads(setup.stdout)
    assert setup.returncode == 0 and status["missing"] == []
    assert status["providers"]["claude_cli"]["login"] == "logged_in", "do not switch account or invoke model on failed login"
    project = tmp_path / "project"; project.mkdir()
    nonce = fresh_nonce("host_binding")
    script = ("import json,os\nfrom pathlib import Path\n"
              f"value={{'nonce':{nonce!r},'bindings':{{name:os.environ.get(name) for name in {names!r}}}}}\n"
              "Path('proof.json').write_text(json.dumps(value),encoding='utf-8')\nprint(json.dumps(value))\n")
    (project / "probe.py").write_text(script, encoding="utf-8")
    schema = {"type": "object", "properties": {"nonce": {"type": "string"}}, "required": ["nonce"], "additionalProperties": False}
    task = TaskDefinition("real_host_bindings", "v1",
        "Use Bash to run exactly `python probe.py` from the project directory. Do not edit the script or proof.json. Return the nonce printed by the script.",
        schema, schema, preset="code_change")
    observations = []
    def observe(snapshot):
        if snapshot.update_trigger == "process_started":
            actual = psutil.Process(snapshot.process_id).environ()
            observations.append({name: actual.get(name) == value for name, value in bindings.items()})
    record = run_task(root, task, {"nonce": nonce}, transport="claude_cli", model=cfg.model, effort=cfg.effort,
        timeout=120, cli_path=str(cfg.program), project_directory=project, command_permits=("python *",), progress_observer=observe)
    evidence_recorder("r23_claude_host_bindings", record)
    assert_completed_record(record, transport="claude_cli", requested_model=cfg.model)
    assert observations and all(all(row.values()) for row in observations)
    assert record["output"] == {"nonce": nonce}
    assert (project / "probe.py").read_text(encoding="utf-8") == script
    assert json.loads((project / "proof.json").read_bytes()) == {"nonce": nonce, "bindings": bindings}
    stdout = base64.b64decode(record["execution_log"]["attempts"][0]["provider_log"]["raw_streams"]["stdout"]["data"]).decode("utf-8")
    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    assert any(event.get("type") == "system" and event.get("subtype") == "init" and "Bash" in event.get("tools", []) for event in events)
    assert any(block.get("type") == "tool_use" and block.get("name") == "Bash" and "python probe.py" in block.get("input", {}).get("command", "")
        for event in events for block in event.get("message", {}).get("content", []) if isinstance(block, dict))
    evidence = Path(os.environ.get("AGENT_RUNTIME_REAL_EVIDENCE_DIR", str(tmp_path)))
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "claude-host-binding-proof.json").write_text(json.dumps({"installed_module": agent_runtime.__file__,
        "setup_login": status["providers"]["claude_cli"]["login"], "observations": observations,
        "script_binding_matches": True, "native_init_has_bash": True, "actual_bash_call": True,
        "record_path": record["record_path"], "authentication_identity_attested": False}, indent=2), encoding="utf-8")
