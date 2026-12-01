import pytest

from agent_runtime import cli, open_task_store, task_definition_ddl
from agent_runtime.definitions import json_bytes


def test_binding_does_not_forward_database_secret(tmp_path, monkeypatch):
    config = tmp_path / ".runtime/config.json"
    config.parent.mkdir()
    config.write_bytes(json_bytes({"release_stores": {"shared": {"schema": "tasks", "database_url_env": "HTTP_PROXY"}}}))
    monkeypatch.setenv("HTTP_PROXY", "secret-do-not-print")
    with pytest.raises(ValueError, match="must not be forwarded") as exc:
        open_task_store(tmp_path, "shared")
    assert "secret-do-not-print" not in str(exc.value)
    with pytest.raises(ValueError, match="identifier"):
        task_definition_ddl("bad; DROP TABLE anything")


def test_conflicting_store_selectors_are_argument_errors(tmp_path):
    with pytest.raises(SystemExit) as exc:
        cli.run_main(["--root", str(tmp_path), "--selection", "s.json", "--definition-store", "shared", "--input", "i.json"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        cli.registry_main(["load", "--root", str(tmp_path), "--store", "shared", "--raw", "--id", "t"])
    assert exc.value.code == 2
