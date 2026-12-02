"""Real CLI tests R-01 (agent-runtime-setup) and R-02 (built wheel clean-room CLI flow)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from agent_runtime.definitions import read_json
from agent_runtime.setup import main as setup_main
from helpers import ALL_PROVIDERS, REPO_ROOT, RealProviderConfig, assert_completed_record, fresh_nonce

_SETUP_PROVIDER_ARG = {
    "claude_cli": "claude",
    "codex_cli": "codex",
    "antigravity_cli": "antigravity",
}
_SETUP_PATH_FLAG = {
    "claude_cli": "--claude-path",
    "codex_cli": "--codex-path",
    "antigravity_cli": "--antigravity-path",
}
_EXPECTED_SKILLS = (
    "agent-runtime-usage",
    "agent-runtime-registration",
    "agent-runtime-test-run",
)


@pytest.mark.real_smoke
@pytest.mark.parametrize("transport", ALL_PROVIDERS)
def test_r01_real_setup_discovers_probes_and_is_idempotent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    provider_config,
    transport: str,
) -> None:
    """R-01: agent-runtime-setup probes real native CLI, writes config/skills, and stays idempotent."""
    cfg: RealProviderConfig = provider_config(transport)
    root = tmp_path / f"setup_{transport}"

    argv = ["--root", str(root), "--provider", _SETUP_PROVIDER_ARG[transport]]
    # Exercise real auto-discovery whenever the CLI lives in a standard host location.
    if cfg.source not in {"PATH", "npm_global", "localappdata"}:
        argv += [_SETUP_PATH_FLAG[transport], str(cfg.program)]

    exit_code = setup_main(argv)
    captured = capsys.readouterr()
    report = json.loads(captured.out)

    assert exit_code == 0, f"setup failed for {transport}: {json.dumps(report, ensure_ascii=False, indent=2)}"
    assert report["status"] == "prepared", report
    assert report["missing"] == [], report

    provider_report = report["providers"][transport]
    assert provider_report["started"] is True, provider_report
    assert isinstance(provider_report.get("version"), str) and provider_report["version"].strip(), provider_report
    resolved_program = Path(provider_report["program"])
    assert resolved_program.is_file(), provider_report
    if os.name == "nt":
        assert resolved_program.suffix.lower() == ".exe", f"expected native .exe, got {resolved_program}"

    # Verify config.json recorded the native executable path
    config_path = root / ".runtime" / "config.json"
    assert config_path.is_file()
    config_bytes_first = config_path.read_bytes()
    config_doc = json.loads(config_bytes_first.decode("utf-8"))
    assert Path(config_doc["provider_cli_paths"][transport]).resolve() == resolved_program.resolve()

    # Verify all 3 operator Skills installed for both Codex (.agents) and Claude (.claude)
    for host_dir in (".agents", ".claude"):
        for skill_name in _EXPECTED_SKILLS:
            skill_file = root / host_dir / "skills" / skill_name / "SKILL.md"
            assert skill_file.is_file(), f"missing installed skill: {skill_file}"

    # Second identical run must be a strict no-op (no changed_paths, identical config bytes)
    exit_code_2 = setup_main(argv)
    captured_2 = capsys.readouterr()
    report_2 = json.loads(captured_2.out)
    assert exit_code_2 == 0, report_2
    assert report_2["status"] == "prepared", report_2
    assert report_2["changed_paths"] == [], f"second setup run was not idempotent: {report_2['changed_paths']}"
    assert config_path.read_bytes() == config_bytes_first


@pytest.fixture(scope="module")
def built_wheel(tmp_path_factory):
    if importlib.util.find_spec("build") is None:
        pytest.skip("unverified: 'build' package is not installed in this Python environment")
    wheel_src = tmp_path_factory.mktemp("real_wheel") / "source"
    shutil.copytree(REPO_ROOT / "src", wheel_src / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for filename in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copyfile(REPO_ROOT / filename, wheel_src / filename)

    build_proc = subprocess.run(
        [sys.executable, "-B", "-m", "build", "--wheel", "--no-isolation"],
        cwd=wheel_src,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert build_proc.returncode == 0, build_proc.stdout + build_proc.stderr
    return next((wheel_src / "dist").glob("*.whl"))


@pytest.fixture(scope="module")
def installed_setup(built_wheel, tmp_path_factory):
    folder = tmp_path_factory.mktemp("installed_runtime")
    venv = folder / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, timeout=90)
    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    result = subprocess.run([str(python), "-m", "pip", "install", "--disable-pip-version-check", str(built_wheel)],
                            cwd=folder, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr
    check = subprocess.run([str(python), "-I", "-c", "import agent_runtime,jsonschema;print(agent_runtime.__file__)"],
                           cwd=folder, capture_output=True, text=True, timeout=15)
    assert check.returncode == 0 and Path(check.stdout.strip()).resolve().is_relative_to(venv.resolve()), check.stderr
    return scripts / ("agent-runtime-setup.exe" if os.name == "nt" else "agent-runtime-setup")


@pytest.mark.real_smoke
@pytest.mark.parametrize("transport", ALL_PROVIDERS)
def test_r17_installed_smoke_is_one_nonce_checked_call(tmp_path, installed_setup, provider_config, evidence_recorder, transport):
    cfg = provider_config(transport)
    root = tmp_path / "smoke project"
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    config = root / ".runtime/config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"provider_cli_paths": {transport: os.path.relpath(cfg.program, root)}}), encoding="utf-8")
    original_config = config.read_bytes()
    prepared = subprocess.run([str(installed_setup), "--root", str(root), "--provider", _SETUP_PROVIDER_ARG[transport]],
        cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=90)
    try:
        preparation = json.loads(prepared.stdout)
    except ValueError:
        pytest.fail(f"setup returned non-JSON: {prepared.stdout!r}; stderr={prepared.stderr!r}")
    assert prepared.returncode == 0, (preparation, prepared.stderr)
    template = next(step.split("call: ", 1)[1] for step in preparation["next_steps"] if " --smoke " in step)
    assert _SETUP_PATH_FLAG[transport] not in template
    quote = (lambda value: "'" + value.replace("'", "''") + "'") if os.name == "nt" else shlex.quote
    command = template.replace("'<model>'", quote(cfg.model)).replace("'<effort>'", quote(cfg.effort))
    shell = [shutil.which("pwsh") or "powershell", "-NoProfile", "-NonInteractive", "-Command"] if os.name == "nt" else ["sh", "-c"]
    result = subprocess.run([*shell, command], cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=180)
    evidence_recorder(f"r17_console_{transport}", {"template": template, "stdout": result.stdout, "stderr": result.stderr})
    try:
        report = json.loads(result.stdout)
    except ValueError:
        pytest.fail(f"generated smoke command returned non-JSON: {result.stdout!r}; stderr={result.stderr!r}")
    assert config.read_bytes() == original_config
    if report.get("smoke", {}).get("record_path"):
        evidence_recorder(f"r17_{transport}", read_json(report["smoke"]["record_path"]))
    assert result.returncode == 0 and report["smoke"]["status"] == "passed", (report, result.stderr)
    record = read_json(report["smoke"]["record_path"])
    assert_completed_record(record, transport=transport, requested_model=cfg.model)
    workspace = Path(record["attempt_workspaces"][0]["workspace_path"])
    assert record["output"] == read_json(workspace / "input.json")
    assert len(list((root / ".runtime/runs").glob("*/record.json"))) == 1
    assert not (root / ".runtime/tasks").exists()
    assert not any("--smoke" in step for step in report["next_steps"])


@pytest.mark.real_full
def test_r02_built_wheel_cli_entrypoints_execute_real_model(
    tmp_path: Path,
    any_primary_provider: RealProviderConfig,
    evidence_recorder,
    installed_setup,
) -> None:
    """R-02: Wheel-only registry/run/inspect with real model and stderr progress."""
    cfg = any_primary_provider

    work_root = tmp_path / "work_root"
    work_root.mkdir()
    material_root = tmp_path / "materials"
    material_root.mkdir()
    nonce = fresh_nonce("wheel")
    (material_root / "note.txt").write_text(
        f"Document ID: {nonce}\n"
        f"Title: Wheel Acceptance Note ({nonce})\n"
        f"Content: Summarize this note in one short sentence and include the exact Document ID {nonce} verbatim.\n",
        encoding="utf-8",
    )

    source_module = (
        REPO_ROOT
        / "tests"
        / "runtime"
        / "fixtures"
        / "source_v4"
        / ".claude"
        / "skills"
        / "test-design-authoring"
        / "runtime_modules"
        / "summarize_note"
    )
    selection_path = tmp_path / "selection.json"
    input_path = tmp_path / "input.json"
    record_out = tmp_path / "record_out.json"
    input_path.write_text("{}\n", encoding="utf-8")

    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)

    def installed(command, arguments):
        executable = installed_setup.with_name(command + (".exe" if os.name == "nt" else ""))
        result = subprocess.run([str(executable), *arguments], cwd=tmp_path, env=environment,
                                capture_output=True, text=True, timeout=240)
        evidence_recorder("r02_console_" + command, {"stdout": result.stdout, "stderr": result.stderr})
        assert result.returncode == 0, (result.stdout, result.stderr)
        try:
            value = json.loads(result.stdout)
        except ValueError:
            pytest.fail(f"{command} returned non-JSON: {result.stdout!r}; stderr={result.stderr!r}")
        return value, result.stderr

    installed("agent-runtime-registry", ["register-module", "--root", str(work_root), "--source", str(source_module),
        "--version", "v1", "--preset", "file_review", "--selection-out", str(selection_path)])
    returned, progress = installed("agent-runtime-test-run", ["--root", str(work_root), "--selection", str(selection_path),
        "--input", str(input_path), "--transport", cfg.transport, "--model", cfg.model, "--effort", cfg.effort,
        "--cli-path", str(cfg.program), "--material-root", str(material_root), "--all-materials",
        "--run-timeout-seconds", "180", "--progress", "--record-out", str(record_out)])
    assert re.search(r"runtime pid=\d+ elapsed=\d+\.\d+s stdout=\d+B stderr=\d+B state=(running|stopped)", progress)
    assert returned == read_json(record_out)
    inspected, _ = installed("agent-runtime-inspect", ["--record", str(record_out), "--view", "output"])

    record = read_json(record_out)
    evidence_recorder(f"r02_{cfg.transport}", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
    assert nonce in record["output"]["summary"], f"real model summary missed nonce {nonce!r}: {record['output']}"

    assert inspected["outcome"] == "completed"
    assert inspected["output"] == record["output"]
