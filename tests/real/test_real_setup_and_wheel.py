"""Real CLI tests R-01 (agent-runtime-setup) and R-02 (built wheel clean-room CLI flow)."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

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


@pytest.mark.real_full
def test_r02_built_wheel_cli_entrypoints_execute_real_model(
    tmp_path: Path,
    any_primary_provider: RealProviderConfig,
    evidence_recorder,
) -> None:
    """R-02: Build wheel, import ONLY from extracted wheel, run registry -> test-run -> inspect with real CLI."""
    if importlib.util.find_spec("build") is None:
        pytest.skip("unverified: 'build' package is not installed in this Python environment")

    cfg = any_primary_provider
    wheel_src = tmp_path / "wheel_src"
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
    wheel_path = next((wheel_src / "dist").glob("*.whl"))

    wheel_site = tmp_path / "wheel_site"
    with zipfile.ZipFile(wheel_path) as archive:
        archive.extractall(wheel_site)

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
    inspect_out = tmp_path / "inspect_out.json"
    input_path.write_text("{}\n", encoding="utf-8")

    # Execute the entire CLI pipeline inside a fresh interpreter whose agent_runtime comes strictly from the wheel
    driver = tmp_path / "run_wheel_cli.py"
    driver.write_text(
        f"""import io, json, sys
from contextlib import redirect_stdout
from pathlib import Path

repo_root = Path({str(REPO_ROOT.resolve())!r})
wheel_site = Path({str(wheel_site.resolve())!r})

cleaned = []
for entry in sys.path:
    if not entry:
        continue
    try:
        resolved = Path(entry).resolve()
    except OSError:
        cleaned.append(entry)
        continue
    if resolved == repo_root or resolved.is_relative_to(repo_root / "src"):
        continue
    cleaned.append(entry)
sys.path[:] = [str(wheel_site), *cleaned]

import agent_runtime
assert Path(agent_runtime.__file__).resolve().is_relative_to(wheel_site), agent_runtime.__file__

from agent_runtime.cli import inspect_main, registry_main, run_main

rc_reg = registry_main([
    "register-module",
    "--root", {str(work_root)!r},
    "--source", {str(source_module)!r},
    "--version", "v1",
    "--preset", "file_review",
    "--selection-out", {str(selection_path)!r},
])
assert rc_reg == 0, f"registry_main failed: {{rc_reg}}"

rc_run = run_main([
    "--root", {str(work_root)!r},
    "--selection", {str(selection_path)!r},
    "--input", {str(input_path)!r},
    "--transport", {cfg.transport!r},
    "--model", {cfg.model!r},
    "--effort", {cfg.effort!r},
    "--cli-path", {str(cfg.program)!r},
    "--material-root", {str(material_root)!r},
    "--all-materials",
    "--run-timeout-seconds", "180",
    "--record-out", {str(record_out)!r},
])
assert rc_run == 0, f"run_main failed: {{rc_run}}"

buf = io.StringIO()
with redirect_stdout(buf):
    rc_ins = inspect_main(["--record", {str(record_out)!r}, "--view", "output"])
assert rc_ins == 0, f"inspect_main failed: {{rc_ins}}"
Path({str(inspect_out)!r}).write_text(buf.getvalue(), encoding="utf-8")
""",
        encoding="utf-8",
    )

    child_env = dict(os.environ)
    child_env.pop("PYTHONPATH", None)
    run_proc = subprocess.run(
        [sys.executable, "-B", str(driver)],
        cwd=tmp_path,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    assert run_proc.returncode == 0, f"wheel CLI pipeline failed:\nSTDOUT:\n{run_proc.stdout}\nSTDERR:\n{run_proc.stderr}"

    record = read_json(record_out)
    evidence_recorder(f"r02_{cfg.transport}", record)
    assert_completed_record(record, transport=cfg.transport, requested_model=cfg.model)
    assert nonce in record["output"]["summary"], f"real model summary missed nonce {nonce!r}: {record['output']}"

    inspected = read_json(inspect_out)
    assert inspected["outcome"] == "completed"
    assert inspected["output"] == record["output"]
