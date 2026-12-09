import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def wheel(tmp_path_factory):
    project = tmp_path_factory.mktemp("wheel_source")
    shutil.copytree(ROOT / "src", project / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("pyproject.toml", "README.md", "LICENSE"):
        shutil.copyfile(ROOT / name, project / name)
    result = subprocess.run([sys.executable, "-B", "-m", "build", "--wheel", "--no-isolation"], cwd=project,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    artifact = next((project / "dist").glob("*.whl"))
    destination = ROOT / "dist"
    destination.mkdir(exist_ok=True)
    shutil.copyfile(artifact, destination / artifact.name)
    return artifact


def test_wheel_contains_only_the_new_runtime_and_operator_skills(wheel):
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        assert "agent_runtime/launch.py" in names
        assert "agent_runtime/trace_observation.py" in names
        assert not any(any('/' + part + '/' in name for part in ("contracts", "ledger", "execution", "testing", "durability", "design_contract")) for name in names)
        assert sum(name.endswith("SKILL.md") for name in names) == 3
        entry = archive.read(next(name for name in names if name.endswith("entry_points.txt"))).decode()
        for name in ("agent-runtime-test-run", "agent-runtime-registry", "agent-runtime-inspect", "agent-runtime-setup", "agent-runtime-archive"):
            assert name in entry


def test_wheel_import_uses_only_standard_library_before_api_access(wheel, tmp_path):
    site = tmp_path / "installed"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site)
    script = f"import sys;sys.path.insert(0,{str(site)!r});import agent_runtime;assert agent_runtime.__version__=='0.3.0.dev7';assert 'jsonschema' not in sys.modules;print(agent_runtime.__file__)"
    result = subprocess.run([sys.executable, "-I", "-S", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert str(site) in result.stdout


def test_installed_wheel_reads_legacy_definition_and_archive_record(wheel, tmp_path):
    site = tmp_path / "installed"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site)
    fixture = Path(__file__).parent / "fixtures"
    script = f'''
import sys,json
from pathlib import Path
sys.path.insert(0,{str(site)!r})
from agent_runtime.legacy import read_legacy_task
from agent_runtime import inspect_test_run_record,setup_runtime,list_local_runs,extract_tool_trace
task=read_legacy_task(json.loads(Path({str(fixture/'definition_dev24.json')!r}).read_text(encoding="utf-8")))
assert task.task_id=="single_module"
assert inspect_test_run_record({str(fixture/'record_dev24.json')!r},view="output")["output"]["verdict"]=="passed"
assert inspect_test_run_record({str(fixture/'record_dev24.json')!r},view="launch")["launch"] is None
assert extract_tool_trace({str(fixture/'record_dev24.json')!r})["schema_version"]=="runtime_tool_trace_v1"
assert list_local_runs(Path({str(tmp_path/'absent')!r}))["runs"]==[]
assert not Path({str(tmp_path/'absent')!r}).exists()
setup_runtime(Path({str(tmp_path/'project')!r}))
assert (Path({str(tmp_path/'project')!r})/".agents/skills/agent-runtime-usage/SKILL.md").is_file()
print("installed compatibility and setup passed")
'''
    result = subprocess.run([sys.executable, "-I", "-c", script], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
