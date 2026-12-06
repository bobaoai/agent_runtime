"""Source declarations must be consumed or explicitly rejected before registration."""
from dataclasses import replace
import json

import pytest

from agent_runtime import cli, task_from_source
from agent_runtime.definitions import json_bytes
from test_runtime import task


@pytest.mark.parametrize("change", [
    {"schema_version": "unknown"}, {"schema_version": None}, {"definition_sha256": "0" * 64},
    {"definition_sha256": None}, {"definition_sha256": ""}, {"extra": 1},
    {"registration_order": 0}, {"registration_order": True},
])
def test_invalid_envelope_never_writes_registration(tmp_path, task, capsys, change):
    source = tmp_path / "source.json"
    source.write_bytes(json_bytes({"schema_version": "runtime_task_definition_v1", "definition": task.as_dict(),
                                  "definition_sha256": task.sha256, **change}))
    root = tmp_path / "host"
    assert cli.registry_main(["register", "--root", str(root), "--bundle", str(source)]) == 1
    assert not root.exists()
    assert capsys.readouterr().err


@pytest.mark.parametrize("arguments", [dict(preset="file_review"), dict(task_id="different"), dict(mcp_connections=("other",))])
def test_native_source_rejects_explicit_conflicts(tmp_path, task, arguments):
    source = tmp_path / "source.json"
    source.write_bytes(json_bytes({"schema_version": "runtime_task_definition_v1", "definition": task.as_dict()}))
    with pytest.raises(ValueError, match="conflict"):
        task_from_source(source, version="v2", **arguments)


def test_original_digest_is_verified_before_version_override(tmp_path, task):
    source = tmp_path / "source.json"
    doc = {"schema_version": "runtime_task_definition_v1", "definition": task.as_dict(), "definition_sha256": task.sha256}
    source.write_bytes(json_bytes(doc))
    assert task_from_source(source, version="v2", preset=task.preset, task_id=task.task_id, mcp_connections=()).version == "v2"
    doc["definition_sha256"] = "0" * 64
    source.write_bytes(json_bytes(doc))
    with pytest.raises(ValueError, match="digest"):
        task_from_source(source, version="v2")


@pytest.mark.parametrize("command", ["register-module", "register-reviewer"])
def test_omitted_arguments_preserve_native_declarations(tmp_path, task, capsys, command):
    task = replace(task, preset="mcp_data", mcp_connections=("selected",))
    source = tmp_path / "source.json"
    source.write_bytes(json_bytes({"schema_version": "runtime_task_definition_v1", "definition": task.as_dict()}))
    assert cli.registry_main([command, "--root", str(tmp_path / "host"), "--source", str(source), "--version", "v2"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["task"]["preset"] == "mcp_data" and result["task"]["mcp_connections"] == ["selected"]
    with pytest.raises(ValueError, match="conflict"):
        task_from_source(source, version="v2", mcp_connections=())
