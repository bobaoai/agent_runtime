"""Task-store acceptance at the public CLI boundary, including errors and side effects."""
import json

import pytest

from agent_runtime import cli, register_task, runtime
from agent_runtime.definitions import json_bytes
from test_runtime import task


@pytest.fixture
def files(tmp_path, task):
    root = tmp_path / "host"
    bundle = tmp_path / "bundle.json"
    bundle.write_bytes(json_bytes({"schema_version": "runtime_task_definition_v1", "definition": task.as_dict()}))
    payload = tmp_path / "input.json"
    payload.write_text("{}")
    return root, bundle, payload


@pytest.mark.parametrize("operation", ["register", "register-module", "register-reviewer", "load", "select", "run-task", "run-selection"])
def test_explicit_empty_store_never_falls_back_to_local(files, task, tmp_path, monkeypatch, capsys, operation):
    root, bundle, payload = files
    selection = tmp_path / "selection.json"
    if operation in {"load", "select", "run-task", "run-selection"}:
        selection.write_bytes(json_bytes(register_task(root, task)["selection"]))
    before = {str(path): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    model_calls = []
    def run(*args, **kwargs):
        model_calls.append(args)
        return {"status": "completed"}
    monkeypatch.setattr(runtime, "run_task", run)
    if operation.startswith("run-"):
        target = ["--task", task.task_id] if operation == "run-task" else ["--selection", str(selection)]
        entry, args = cli.run_main, ["--root", str(root), *target, "--definition-store", "", "--input", str(payload)]
    else:
        target = (["--bundle", str(bundle)] if operation == "register" else
                  ["--source", str(bundle), "--version", "v1"] if operation.startswith("register-") else ["--id", task.task_id])
        entry, args = cli.registry_main, [operation, "--root", str(root), "--store", "", *target]
    with pytest.raises(SystemExit) as exc:
        entry(args)
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "store" in captured.err
    assert model_calls == []
    assert before == {str(path): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    if operation.startswith("register"):
        assert not root.exists()


@pytest.mark.parametrize("operation", ["register", "load", "run"])
def test_real_psycopg_parse_error_never_exposes_dsn_secret(files, task, monkeypatch, capsys, operation):
    root, bundle, payload = files
    secret = "CLI_CANARY_PASSWORD with space"
    monkeypatch.setenv("TASK_STORE_DSN", f"postgresql://u:{secret}@127.0.0.1:1/db")
    (root / ".runtime").mkdir(parents=True)
    (root / ".runtime/config.json").write_bytes(json_bytes({"release_stores": {
        "aux": {"schema": "tasks", "database_url_env": "TASK_STORE_DSN"}}}))
    monkeypatch.setattr(runtime, "run_task", lambda *args, **kwargs: pytest.fail("database failure must precede model invocation"))
    if operation == "run":
        status = cli.run_main(["--root", str(root), "--task", task.task_id, "--definition-store", "aux", "--input", str(payload)])
    else:
        target = ["--bundle", str(bundle)] if operation == "register" else ["--id", task.task_id]
        status = cli.registry_main([operation, "--root", str(root), "--store", "aux", *target])
    captured = capsys.readouterr()
    assert status == 1 and captured.out == ""
    assert "CLI_CANARY_PASSWORD" not in captured.out + captured.err
    error = json.loads(captured.err)
    assert error["error_type"] == "ProgrammingError" and error["detail"] is None
    assert "sqlstate" in error
    assert not (root / ".runtime/tasks").exists() and not (root / ".runtime/runs").exists()
