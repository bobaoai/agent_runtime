"""Example acceptance and failure paths; substitutes here never count as live CLI tests."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from agent_runtime import run_task
from test_runtime import FakeCLI

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


@pytest.fixture
def sample():
    spec = importlib.util.spec_from_file_location("example05", EXAMPLES / "05_python_e2e_archive.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def configure_run(sample, monkeypatch, tmp_path, fault=None):
    def run(root, task, payload, **kwargs):
        target = kwargs["project_directory"] / "out/report.txt"
        if fault != "missing":
            target.parent.mkdir()
            target.write_bytes((payload["nonce"] + ("\n" if fault == "bytes" else "")).encode())
        kwargs.pop("cli_path")
        return run_task(root, task, payload, cli_path=sys.executable,
            process_runner=FakeCLI(output={"nonce": "wrong" if fault == "output" else payload["nonce"]}), **kwargs)
    monkeypatch.setattr(sample, "run_task", run)
    return argparse.Namespace(work_dir=str(tmp_path / "work"), transport="claude_cli", model="test-model",
                              effort="low", cli_path=None, pg_dsn=None)


@pytest.mark.parametrize("fault", [None, "missing", "output", "bytes"])
def test_python_example_checks_capture_and_business_bytes(sample, monkeypatch, tmp_path, fault):
    args = configure_run(sample, monkeypatch, tmp_path, fault)
    assert sample.run_e2e(args) == (0 if fault is None else 1)


@pytest.mark.parametrize("status", ["write_failed", "readback_failed"])
def test_python_example_preserves_failed_archive_receipt_and_scene(sample, monkeypatch, tmp_path, status):
    import psycopg
    args = configure_run(sample, monkeypatch, tmp_path)
    args.pg_dsn = "not-a-real-connection"
    sql = []
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, statement): sql.append(statement)
        def commit(self): pass
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: Connection())
    monkeypatch.setattr(sample.PostgresTestRunArchiveStore, "from_dsn", lambda *args, **kwargs: object())
    def save(root, record, *, receipt_out, store):
        receipt = {"archive_status": status, "archive_id": "review_failed_archive"}
        receipt_out.write_text(json.dumps(receipt))
        return receipt
    monkeypatch.setattr(sample, "save_test_run_archive", save)
    monkeypatch.setattr(sample, "list_test_run_archives", lambda *args, **kwargs: pytest.fail("must stop before lost-receipt demo"))
    assert sample.run_e2e(args) == 1
    work = Path(args.work_dir)
    assert json.loads((work / "archive_receipt.json").read_text())["archive_status"] == status
    assert (work / "project/out/report.txt").read_text().startswith("ex05_")
    assert not any(statement.startswith("DROP SCHEMA") for statement in sql)


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell examples")
@pytest.mark.parametrize("example,fault", [(name, "register") for name in (
    "01_structured_output", "02_file_review", "03_code_change_deliverables", "04_mcp_native_project")]
    + [("01_structured_output", "replay"), ("02_file_review", "inspect"),
       ("03_code_change_deliverables", "business"), ("04_mcp_native_project", "python")])
def test_powershell_examples_stop_on_native_failure(tmp_path, example, fault):
    # Runtime commands return controlled statuses. The business Python assertion is real.
    def quote(path): return "'" + str(path).replace("'", "''") + "'"
    harness = tmp_path / "probe.ps1"
    harness.write_text(f"""
$ErrorActionPreference = 'Stop'
$global:RunCount = 0
function global:agent-runtime-registry {{ $global:LASTEXITCODE = $(if ('{fault}' -eq 'register') {{ 7 }} else {{ 0 }}); '{{}}' }}
function global:agent-runtime-inspect {{ $global:LASTEXITCODE = $(if ('{fault}' -eq 'inspect') {{ 7 }} else {{ 0 }}); '{{}}' }}
function global:agent-runtime-setup {{ $global:LASTEXITCODE = 0; '{{}}' }}
function global:agent-runtime-test-run {{
    $global:RunCount++
    $global:LASTEXITCODE = $(if ('{fault}' -eq 'replay' -and $global:RunCount -eq 2) {{ 7 }} else {{ 0 }})
    '{{"run_id":"test","status":"completed","output":{{"sample_result":17.5}},"usage":{{}},"deliverables":[]}}'
}}
function global:python {{
    if ('{fault}' -eq 'python') {{ $global:LASTEXITCODE = 7; ''; return }}
    & {quote(sys.executable)} @args
    $global:LASTEXITCODE = $LASTEXITCODE
}}
& {quote(EXAMPLES / example / 'run.ps1')} -WorkDir {quote(tmp_path / 'work')}
Write-Output 'UNEXPECTED_SUCCESS'
""", encoding="utf-8-sig")
    result = subprocess.run([shutil.which("pwsh") or "powershell", "-NoProfile", "-File", str(harness)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "UNEXPECTED_SUCCESS" not in result.stdout
    assert "failed with exit code" in result.stderr, result.stderr
    if fault == "business":
        assert "AssertionError: 35.0" in result.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell examples")
def test_archive_example_requires_binding_before_creating_project(tmp_path):
    result = subprocess.run([shutil.which("pwsh") or "powershell", "-NoProfile", "-File",
        str(EXAMPLES / "03_code_change_deliverables/run.ps1"), "-WorkDir", str(tmp_path), "-Archive"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode != 0 and "-Archive requires run_archive" in result.stderr
    assert not (tmp_path / "project").exists() and not (tmp_path / "host").exists()
