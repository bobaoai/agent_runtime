"""Bounded local setup and the existing command entry points."""
import hashlib
import json
import os
from pathlib import Path
import re

import pytest

from agent_runtime import load_runtime_config, setup_runtime
from agent_runtime.foundation import foundation_environment_setup as setup
from test_agent_runtime_claude_native_tools import _require_symlink


def _snapshot(root):
    return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


def test_missing_config_has_no_setup_or_resource_side_effect(tmp_path):
    root = tmp_path / "not_created"
    assert load_runtime_config(root) == {"provider_cli_paths": {}, "read_only_dependencies": (),
        "attempt_workspace_root": root.resolve() / ".runtime" / "attempt_workspaces", "mcp_servers": {},
        "release_stores": {}, "run_archive": None}
    assert not root.exists()


def test_config_resolves_host_locators_without_opening_unused_resources(tmp_path, monkeypatch):
    root = tmp_path / "host"
    config = root / ".runtime/config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"provider_cli_paths": {"claude_cli": "bin/claude", "codex_cli": "absent/codex"},
        "read_only_dependencies": [".venv", str(tmp_path / "external-library")]}))
    before = _snapshot(root)
    monkeypatch.chdir(tmp_path)
    result = load_runtime_config(root)
    assert result == {"provider_cli_paths": {"claude_cli": root / "bin/claude", "codex_cli": root / "absent/codex"},
        "read_only_dependencies": (root / ".venv", tmp_path / "external-library"),
        "attempt_workspace_root": root.resolve() / ".runtime" / "attempt_workspaces", "mcp_servers": {},
        "release_stores": {}, "run_archive": None}
    assert _snapshot(root) == before and not (root / ".agents").exists()
    result["provider_cli_paths"]["claude_cli"] = Path("changed")
    assert load_runtime_config(root)["provider_cli_paths"]["claude_cli"] == root / "bin/claude"


@pytest.mark.parametrize("body", ["[]", "null", "{", '{"model_id":"forbidden"}',
    '{"provider_cli_paths":{"unknown":"program"}}', '{"provider_cli_paths":[]}',
    '{"read_only_dependencies":"library"}', '{"read_only_dependencies":[""]}',
    '{"provider_cli_paths":{"claude_cli":true}}', '{"read_only_dependencies":["x\\u0000y"]}',
    '{"read_only_dependencies":[],"read_only_dependencies":["override"]}'])
def test_invalid_config_never_creates_setup_or_changes_content(tmp_path, body):
    config = tmp_path / ".runtime/config.json"
    config.parent.mkdir()
    config.write_text(body)
    with pytest.raises(ValueError):
        load_runtime_config(tmp_path)
    assert config.read_text() == body and not (tmp_path / ".agents").exists()


@pytest.mark.deterministic
def test_resource_file_resolves_only_host_locators_and_preserves_command_argv(tmp_path, monkeypatch):
    from agent_runtime.testing.execution_local_test_run import _resource_arguments
    file = tmp_path / "request/resources.json"
    file.parent.mkdir()
    command = {"command_id": "unit", "argv": ["python", "-m", "pytest", "tests"],
               "cwd": "source", "timeout_seconds": 15}
    file.write_text(json.dumps({"material_root": "tree", "material_files": [],
        "read_only_dependencies": ["../library"], "commands": [command]}))
    monkeypatch.chdir(tmp_path)
    result = _resource_arguments(file)
    assert result["material_root"] == file.parent / "tree"
    assert result["read_only_dependencies"] == (file.parent / "../library",)
    assert result["commands"] == (command,) and result["material_files"] == ()
    file.write_text('{"read_only_dependencies":[]}')
    assert _resource_arguments(file) == {"read_only_dependencies": ()}
    assert _resource_arguments(None) == {}


@pytest.mark.deterministic
@pytest.mark.parametrize("document", [{"profile": {}}, {"commands": {}}, {"material_root": 1},
                                       {"read_only_dependencies": [False]}, []])
def test_resource_file_rejects_unknown_configuration_and_wrong_shapes(tmp_path, document):
    from agent_runtime.testing.execution_local_test_run import _resource_arguments
    file = tmp_path / "resources.json"
    file.write_text(json.dumps(document))
    with pytest.raises(ValueError):
        _resource_arguments(file)


@pytest.fixture
def package(tmp_path, monkeypatch):
    root = tmp_path / "package"
    for name in setup._SKILLS:
        target = root / "skills" / name / "SKILL.md"
        target.parent.mkdir(parents=True)
        target.write_text("package content: " + name)
    monkeypatch.setattr(setup, "files", lambda _: root)
    return root


def test_first_setup_and_ready_path_only_touch_fixed_local_resources(tmp_path, package, monkeypatch):
    root = tmp_path / "host"
    definition = root / ".runtime/module/existing/v1.json"
    definition.parent.mkdir(parents=True)
    definition.write_text("opaque registered definition")
    other = root / ".claude/skills/user/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("user content")
    before = _snapshot(root)
    written = setup_runtime(root)
    assert len(written) == 2 * len(setup._SKILLS) + 1
    assert definition.read_text() == "opaque registered definition"
    assert other.read_text() == "user content"
    for host in setup._HOSTS:
        for name in setup._SKILLS:
            assert (root / host / "skills" / name / "SKILL.md").read_bytes() == (
                package / "skills" / name / "SKILL.md").read_bytes()
    current = _snapshot(root)
    assert all(current[path] == value for path, value in before.items())
    monkeypatch.setattr(Path, "glob", lambda *a, **k: pytest.fail("setup must not scan"))
    monkeypatch.setattr(Path, "rglob", lambda *a, **k: pytest.fail("setup must not scan"))
    monkeypatch.setattr(setup, "_write", lambda *a: pytest.fail("ready setup must not write"))
    for _ in range(5):
        assert setup_runtime(root) == ()
    assert all((root / path).read_bytes() == body and (root / path).stat().st_mtime_ns == modified
               for path, (body, modified) in current.items())


@pytest.mark.deterministic
def test_setup_creates_absent_root_and_repairs_only_missing_resource(tmp_path, package):
    root = tmp_path / "new/host"
    assert len(setup_runtime(root)) == 2 * len(setup._SKILLS) + 1
    missing = root / ".agents/skills/agent-runtime-test-run/SKILL.md"
    missing.unlink()
    assert setup_runtime(root) == (missing,)


def test_managed_resource_upgrade_and_same_content_adoption(tmp_path, package):
    root = tmp_path / "host"
    setup_runtime(root)
    source = package / "skills/agent-runtime-registration/SKILL.md"
    source.write_text("next reviewed registration method")
    assert len(setup_runtime(root)) == 3
    metadata = root / ".runtime/setup.json"
    metadata.unlink()
    assert setup_runtime(root) == (metadata,)


@pytest.mark.deterministic
def test_root_prepared_with_two_operator_skills_gains_the_usage_skill_once(tmp_path, package, monkeypatch):
    """A root set up by 0.2.0.dev11 (two Skills recorded) receives agent-runtime-usage, then setup is a no-op."""
    root = tmp_path / "host"
    earlier = ("agent-runtime-registration", "agent-runtime-test-run")
    monkeypatch.setattr(setup, "_SKILLS", earlier)
    setup_runtime(root)
    recorded = json.loads((root / ".runtime/setup.json").read_text())["skill_sha256"]
    assert set(recorded) == set(earlier) and not (root / ".claude/skills/agent-runtime-usage").exists()
    monkeypatch.undo()
    monkeypatch.setattr(setup, "files", lambda _: package)
    before = _snapshot(root)
    written = setup_runtime(root)
    # Every Skill added since then (agent-runtime-usage, and agent-runtime-task-data from 0.2.0.dev23).
    assert set(written) == {root / host / "skills" / name / "SKILL.md" for host in setup._HOSTS
                            for name in ("agent-runtime-usage", "agent-runtime-task-data")} | {
        root / ".runtime/setup.json"}
    assert all(_snapshot(root)[path] == value for path, value in before.items() if path.name != "setup.json")
    assert set(json.loads((root / ".runtime/setup.json").read_text())["skill_sha256"]) == set(setup._SKILLS)
    assert setup_runtime(root) == ()


@pytest.mark.deterministic
def test_root_prepared_with_three_skills_gains_the_task_data_skill_once(tmp_path, monkeypatch):
    """A 0.2.0.dev22 root (three Skills recorded) receives agent-runtime-task-data; the others stay as they are."""
    root = tmp_path / "host"
    earlier = ("agent-runtime-registration", "agent-runtime-test-run", "agent-runtime-usage")
    monkeypatch.setattr(setup, "_SKILLS", earlier)
    setup_runtime(root)
    monkeypatch.undo()
    before = _snapshot(root)
    written = setup_runtime(root)
    assert set(written) == {root / host / "skills" / "agent-runtime-task-data" / "SKILL.md"
                            for host in setup._HOSTS} | {root / ".runtime/setup.json"}
    assert all(_snapshot(root)[path] == value for path, value in before.items() if path.name != "setup.json")
    packaged = (Path(setup.__file__).parents[1] / "skills/agent-runtime-task-data/SKILL.md").read_bytes()
    assert all((root / host / "skills/agent-runtime-task-data/SKILL.md").read_bytes() == packaged
               for host in setup._HOSTS)
    assert setup_runtime(root) == ()


def test_known_predecessor_uses_exact_content_not_name(tmp_path, package, monkeypatch):
    root = tmp_path / "host"
    target = root / ".agents/skills/agent-runtime-registration/SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"reviewed predecessor")
    monkeypatch.setattr(setup, "_LEGACY_SKILL_SHA256", {
        "agent-runtime-registration": {hashlib.sha256(target.read_bytes()).hexdigest()}})
    assert len(setup_runtime(root)) == 2 * len(setup._SKILLS) + 1
    target.write_bytes(b"locally modified predecessor")
    before = _snapshot(root)
    with pytest.raises(ValueError, match="local Skill content"):
        setup_runtime(root)
    assert _snapshot(root) == before


@pytest.mark.deterministic
def test_unknown_content_preflight_writes_nothing(tmp_path, package):
    root = tmp_path / "host"
    target = root / ".claude/skills/agent-runtime-test-run/SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("user's different Skill")
    before = _snapshot(root)
    with pytest.raises(ValueError, match=re.escape(str(target))):
        setup_runtime(root)
    assert _snapshot(root) == before
    assert not (root / ".runtime").exists()


@pytest.mark.parametrize("value", ["{", "null", "[]", '{"format":"wrong","skill_sha256":{}}',
    '{"format":"agent_runtime_setup_v1","skill_sha256":{"unknown":"a"}}',
    '{"format":"agent_runtime_setup_v1","skill_sha256":{"agent-runtime-registration":2}}'])
def test_invalid_setup_metadata_is_not_replaced(tmp_path, package, value):
    root = tmp_path / "host"
    target = root / ".runtime/setup.json"
    target.parent.mkdir(parents=True)
    target.write_text(value)
    before = _snapshot(root)
    with pytest.raises(ValueError, match="Invalid Runtime setup metadata"):
        setup_runtime(root)
    assert _snapshot(root) == before


@pytest.mark.deterministic
@pytest.mark.parametrize("relative", [".runtime/setup.json", ".agents/skills"])
def test_fixed_target_symlinks_do_not_escape(tmp_path, package, relative):
    """Setup writes only its own files: a link at any fixed component is refused (one intermediate, one final row)."""
    _require_symlink(tmp_path)
    root = tmp_path / "host"
    target = root / relative
    target.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    protected = outside / "keep"
    protected.write_text("protected")
    target.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        setup_runtime(root)
    assert protected.read_text() == "protected"
    assert sorted(p.name for p in outside.iterdir()) == ["keep"]


def test_native_file_error_does_not_replace_directory(tmp_path, package):
    root = tmp_path / "host"
    target = root / ".agents/skills/agent-runtime-registration/SKILL.md"
    target.mkdir(parents=True)
    with pytest.raises(ValueError, match="not a regular file"):
        setup_runtime(root)
    assert target.is_dir() and not (root / ".runtime").exists()


@pytest.mark.deterministic
def test_metadata_write_failure_can_finish_with_same_package(tmp_path, package, monkeypatch):
    root = tmp_path / "host"
    original = setup._write
    def interrupted(path, content):
        if path.name == "setup.json":
            raise OSError("setup metadata write failed")
        original(path, content)
    monkeypatch.setattr(setup, "_write", interrupted)
    with pytest.raises(OSError, match="metadata write failed"):
        setup_runtime(root)
    assert (root / ".claude/skills/agent-runtime-test-run/SKILL.md").is_file()
    monkeypatch.setattr(setup, "_write", original)
    assert setup_runtime(root) == (root / ".runtime/setup.json",)
    assert setup_runtime(root) == ()


def test_atomic_write_failure_cleans_own_temporary_file(tmp_path, package, monkeypatch):
    root = tmp_path / "host"
    def refuse(*args):
        raise OSError("replace denied")
    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(OSError, match="replace denied"):
        setup_runtime(root)
    assert _snapshot(root) == {}


@pytest.mark.parametrize("command", ["load", "register", "register-reviewer"])
def test_registration_commands_setup_before_business_dispatch(tmp_path, monkeypatch, command):
    from agent_runtime.registry import registry_local_persistence as cli
    events = []
    monkeypatch.setattr(setup, "setup_runtime", lambda root: events.append(("setup", root)))
    monkeypatch.setattr(cli, "_run_command", lambda args: events.append(("operation", args.command)) or 0)
    arguments = {"load": ["--kind", "module", "--id", "sample"],
        "register": ["--bundle", "bundle.json", "--plugin-id", "sample", "--plugin-version", "v1"],
        "register-reviewer": ["--skill-id", "sample", "--module-id", "sample", "--version", "v1"]}
    assert cli.main([command, "--root", str(tmp_path), *arguments[command]]) == 0
    assert events == [("setup", tmp_path), ("operation", command)]


@pytest.mark.deterministic
def test_test_run_setup_precedes_preparation_once_and_failure_stops(tmp_path, monkeypatch, capsys):
    """The API owns setup: the CLI adds no second setup, and a setup failure stops preparation."""
    from agent_runtime.testing import conformance_local_test_run as cli
    events = []
    payload = tmp_path / "input.json"
    payload.write_text("{}")
    def prepare(root):
        events.append("setup")
    def preparation(*args, **kwargs):
        events.append("prepare")
        raise LookupError("stop after preparation starts")
    monkeypatch.setattr(setup, "setup_runtime", prepare)
    monkeypatch.setattr(cli, "_prepare_local_workflow_module_with_sources", preparation)
    args = ["--root", str(tmp_path), "--workflow", "sample", "--input", str(payload)]
    assert cli.main(args) == 1 and events == ["setup", "prepare"]
    assert json.loads(capsys.readouterr().err)["detail"] == "stop after preparation starts"
    def fail(root):
        events.append("setup")
        raise ValueError("setup conflict")
    monkeypatch.setattr(setup, "setup_runtime", fail)
    events.clear()
    assert cli.main(args) == 1 and events == ["setup"]
    captured = capsys.readouterr()
    assert not captured.out and json.loads(captured.err)["detail"] == "setup conflict"


@pytest.mark.deterministic
def test_argument_errors_and_help_do_not_run_setup(tmp_path, monkeypatch):
    from agent_runtime.registry import registry_local_persistence as registry
    from agent_runtime.testing import conformance_local_test_run as evaluation
    monkeypatch.setattr(setup, "setup_runtime", lambda root: pytest.fail("must parse first"))
    for main in (registry.main, evaluation.main):
        with pytest.raises(SystemExit) as help_result:
            main(["--help"])
        assert help_result.value.code == 0
        with pytest.raises(SystemExit) as bad:
            main(["--unknown"])
        assert bad.value.code == 2


def test_setup_failure_stops_registration_dispatch(tmp_path, monkeypatch, capsys):
    from agent_runtime.registry import registry_local_persistence as cli
    def conflict(root):
        raise ValueError("local setup conflict")
    monkeypatch.setattr(setup, "setup_runtime", conflict)
    monkeypatch.setattr(cli, "_run_command", lambda *a: pytest.fail("must not register/load"))
    assert cli.main(["load", "--root", str(tmp_path), "--kind", "module", "--id", "test"]) == 1
    result = capsys.readouterr()
    assert not result.out and json.loads(result.err)["detail"] == "local setup conflict"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO probe")
@pytest.mark.parametrize("relative", [".runtime/setup.json", ".agents/skills/agent-runtime-registration/SKILL.md"])
def test_fifo_is_rejected_without_opening_its_content(tmp_path, package, monkeypatch, relative):
    root = tmp_path / "host"
    target = root / relative
    target.parent.mkdir(parents=True)
    os.mkfifo(target)
    original = Path.read_bytes
    def checked(path):
        if path == target:
            pytest.fail("FIFO must not be opened for reading")
        return original(path)
    monkeypatch.setattr(Path, "read_bytes", checked)
    with pytest.raises(ValueError, match="not a regular file"):
        setup_runtime(root)
    assert not (root / ".claude").exists()


def test_literal_tilde_root_has_the_same_meaning_for_setup_and_load(tmp_path, package, monkeypatch, capsys):
    from agent_runtime.registry import registry_local_persistence as cli
    monkeypatch.chdir(tmp_path)
    # A regression must not accidentally prepare the real user's home.
    monkeypatch.setattr(Path, "expanduser", lambda self: pytest.fail("no implicit tilde expansion"))
    seen = []
    load = cli.load_runtime_registration
    def observed(root, *args):
        seen.append(root.resolve())
        return load(root, *args)
    monkeypatch.setattr(cli, "load_runtime_registration", observed)
    assert cli.main(["load", "--root", "~/host", "--kind", "module", "--id", "absent"]) == 1
    target = tmp_path / "~/host"
    assert (target / ".runtime/setup.json").is_file()
    assert (target / ".agents/skills/agent-runtime-registration/SKILL.md").is_file()
    assert seen == [target]
    assert json.loads(capsys.readouterr().err)["detail"] == "No registered module: absent"
