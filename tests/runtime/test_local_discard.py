import json
from pathlib import Path
import sys

import pytest

from agent_runtime import discard_local_attempts, run_task, register_task
from agent_runtime import cli
from agent_runtime.definitions import json_bytes
from agent_runtime.invocation.invocation_workspace_preparation import _hold_lease
from test_runtime import task, FakeCLI

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="non-acquiring lease observation is Windows-only")


def aged_run(root, task):
    register_task(root, task)
    record = run_task(root, task, {}, cli_path=sys.executable, process_runner=FakeCLI())
    workspace = Path(record["attempt_workspaces"][0]["workspace_path"])
    seal = workspace / ".agent_runtime_attempt_seal.json"
    doc = json.loads(seal.read_text())
    doc["effective_at_utc"] = "2020-01-01T00:00:00Z"
    seal.write_bytes(json_bytes(doc))
    return record, workspace


def test_preview_is_read_only_then_apply_deletes_only_owned_attempt(tmp_path, task, capsys):
    record, workspace = aged_run(tmp_path, task)
    untouched = tmp_path / "business.txt"
    untouched.write_text("original")
    before = {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    argv = ["--discard-local", "--root", str(tmp_path), "--retention-seconds", "86400"]
    assert cli.inspect_main(argv) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["attempts"][0]["outcome"] == "cleanable"
    assert preview["archive_check"] == "not_performed"
    assert before == {str(p): p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert cli.inspect_main([*argv, "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["attempts"][0]["outcome"] == "deleted"
    assert not workspace.exists()
    assert Path(record["record_path"]).read_bytes() == before[record["record_path"]]
    assert untouched.read_text() == "original"
    assert list((tmp_path / ".runtime/tasks").rglob("*.json"))
    assert discard_local_attempts(tmp_path, retention_seconds=1, query=False)["attempts"][0]["outcome"] == "absent"


@pytest.mark.parametrize("blocker", ["active", "running", "uncertain_stop", "unsealed", "hold", "fresh", "foreign"])
def test_expiry_never_overrides_lifecycle_or_ownership(tmp_path, task, blocker):
    record, workspace = aged_run(tmp_path, task)
    if blocker == "running":
        record["status"] = "running"
    if blocker == "uncertain_stop":
        record["process"]["stop_confirmed"] = False
    if blocker == "unsealed":
        (workspace / ".agent_runtime_attempt_seal.json").unlink()
    if blocker == "foreign":
        marker = workspace / ".agent_runtime_attempt.json"
        doc = json.loads(marker.read_text())
        doc["run_id"] = "another_run"
        marker.write_bytes(json_bytes(doc))
    Path(record["record_path"]).write_bytes(json_bytes(record))
    options = dict(retention_seconds=10**20 if blocker == "fresh" else 1, query=False, retention_hold=blocker == "hold")
    if blocker == "active":
        with _hold_lease(workspace):
            result = discard_local_attempts(tmp_path, **options)
    else:
        result = discard_local_attempts(tmp_path, **options)
    assert workspace.exists()
    assert result["unreadable"] or result["attempts"][0]["outcome"] == "retained"


def test_discard_requires_explicit_positive_policy(tmp_path):
    for value in (None, 0, -1, True):
        with pytest.raises(ValueError):
            discard_local_attempts(tmp_path, retention_seconds=value)
    with pytest.raises(SystemExit) as exc:
        cli.inspect_main(["--discard-local", "--root", str(tmp_path), "--apply"])
    assert exc.value.code == 2
