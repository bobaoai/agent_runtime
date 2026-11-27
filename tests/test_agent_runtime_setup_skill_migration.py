"""Setup replaces the retired agent-runtime-evaluation Skill with agent-runtime-test-run and retires
the 0.2.0.dev23 agent-runtime-task-data Skill, keeping locally changed content."""
import hashlib
import json
from importlib.resources import files
from pathlib import Path

import pytest

from agent_runtime.foundation import foundation_environment_setup as setup


FIXTURES = Path(__file__).parent / "fixtures/operator_skills_dev7"
OLD = "agent-runtime-evaluation"
NEW = "agent-runtime-test-run"
REGISTRATION = "agent-runtime-registration"
USAGE = "agent-runtime-usage"  # Added in 0.2.0.dev12; a dev7 root receives it with the migration.
HOSTS = (".agents", ".claude")


def _digest(body):
    return hashlib.sha256(body).hexdigest()


def _dev7_root(root, *, evaluation=None, registration=None, metadata=True):
    """Lay out a root exactly as 0.2.0.dev7 setup left it, optionally with local edits."""
    evaluation = (FIXTURES / f"{OLD}.SKILL.md").read_bytes() if evaluation is None else evaluation
    registration = (FIXTURES / f"{REGISTRATION}.SKILL.md").read_bytes() if registration is None else registration
    for host in HOSTS:
        for name, body in ((OLD, evaluation), (REGISTRATION, registration)):
            path = root / host / "skills" / name / "SKILL.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
    if metadata:
        state = root / ".runtime/setup.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"format": "agent_runtime_setup_v1", "skill_sha256": {
            OLD: _digest(evaluation), REGISTRATION: _digest(registration)}}, sort_keys=True, indent=2) + "\n")
    return root


def _files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _packaged(name):
    return files("agent_runtime").joinpath("skills", name, "SKILL.md").read_bytes()


def _assert_migrated(root):
    for host in HOSTS:
        assert (root / host / "skills" / NEW / "SKILL.md").read_bytes() == _packaged(NEW)
        assert (root / host / "skills" / REGISTRATION / "SKILL.md").read_bytes() == _packaged(REGISTRATION)
        assert (root / host / "skills" / USAGE / "SKILL.md").read_bytes() == _packaged(USAGE)
        assert not (root / host / "skills" / OLD).exists()
    state = json.loads((root / ".runtime/setup.json").read_text())
    assert state["skill_sha256"] == {name: _digest(_packaged(name)) for name in (NEW, REGISTRATION, USAGE)}


@pytest.mark.deterministic
def test_exact_dev7_skills_are_migrated_and_the_next_setup_writes_nothing(tmp_path):
    root = _dev7_root(tmp_path)
    written = setup.setup_runtime(root)
    _assert_migrated(root)
    assert {Path(p).relative_to(root).as_posix() for p in written} >= {f"{host}/skills/{OLD}/SKILL.md" for host in HOSTS}
    assert setup.setup_runtime(root) == ()


@pytest.mark.deterministic
def test_dev7_skills_without_metadata_are_still_recognized_by_exact_hash(tmp_path):
    root = _dev7_root(tmp_path, metadata=False)
    setup.setup_runtime(root)
    _assert_migrated(root)


@pytest.mark.deterministic
def test_a_retired_skill_with_its_recorded_hash_is_removed(tmp_path):
    body = b"---\nname: agent-runtime-evaluation\n---\nrecorded by an earlier setup\n"
    root = _dev7_root(tmp_path, evaluation=body)
    setup.setup_runtime(root)
    _assert_migrated(root)


@pytest.mark.deterministic
def test_a_locally_changed_retired_skill_blocks_every_write(tmp_path):
    root = _dev7_root(tmp_path, metadata=True)
    (root / ".claude/skills" / OLD / "SKILL.md").write_bytes(b"local notes the operator kept\n")
    before = _files(root)
    with pytest.raises(ValueError, match="local content in a retired Skill"):
        setup.setup_runtime(root)
    assert _files(root) == before


@pytest.mark.deterministic
def test_an_occupied_new_skill_target_blocks_every_write(tmp_path):
    root = _dev7_root(tmp_path)
    target = root / ".agents/skills" / NEW / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"someone else's skill\n")
    before = _files(root)
    with pytest.raises(ValueError, match="local Skill content"):
        setup.setup_runtime(root)
    assert _files(root) == before


def _operations(monkeypatch, root, *, fail_at=None):
    order = []
    write, remove = setup._write, setup._remove
    def guard(kind, path):
        if fail_at is not None and len(order) == fail_at:
            raise OSError("interrupted")
        order.append((kind, Path(path).relative_to(root).as_posix()))
    monkeypatch.setattr(setup, "_write", lambda path, content: (guard("write", path), write(path, content)))
    monkeypatch.setattr(setup, "_remove", lambda path: (guard("remove", path), remove(path)))
    return order


@pytest.mark.deterministic
def test_new_skills_are_written_before_retired_files_are_removed_and_metadata_is_last(tmp_path, monkeypatch):
    root = _dev7_root(tmp_path)
    order = _operations(monkeypatch, root)
    setup.setup_runtime(root)
    kinds = [kind for kind, _ in order]
    new_writes = [i for i, (kind, path) in enumerate(order) if kind == "write" and f"/{NEW}/" in path]
    removals = [i for i, (kind, _) in enumerate(order) if kind == "remove"]
    assert len(new_writes) == 2 and len(removals) == 2 and max(new_writes) < min(removals)
    assert order[-1] == ("write", ".runtime/setup.json") and kinds.count("write") == len(order) - 2


@pytest.mark.deterministic
@pytest.mark.parametrize("fail_at", range(9))
def test_an_interrupted_migration_converges_when_setup_is_repeated(tmp_path, monkeypatch, fail_at):
    root = _dev7_root(tmp_path)
    with monkeypatch.context() as patch:
        _operations(patch, root, fail_at=fail_at)
        with pytest.raises(OSError, match="interrupted"):
            setup.setup_runtime(root)
    setup.setup_runtime(root)
    _assert_migrated(root)
    assert setup.setup_runtime(root) == ()


@pytest.mark.deterministic
def test_a_retired_skill_left_under_new_metadata_is_still_removed(tmp_path):
    root = tmp_path
    setup.setup_runtime(root)
    residual = root / ".claude/skills" / OLD / "SKILL.md"
    residual.parent.mkdir(parents=True)
    residual.write_bytes((FIXTURES / f"{OLD}.SKILL.md").read_bytes())
    assert setup.setup_runtime(root) == (residual.resolve(),)
    assert not residual.parent.exists()


@pytest.mark.deterministic
def test_an_emptied_retired_folder_is_removed_on_the_next_setup(tmp_path):
    root = tmp_path
    setup.setup_runtime(root)
    folder = root / ".agents/skills" / OLD
    folder.mkdir(parents=True)
    setup.setup_runtime(root)
    assert not folder.exists()
    assert setup.setup_runtime(root) == ()


# --- 0.2.0.dev23 agent-runtime-task-data: retired, the three operator Skills stay -------------------

TASK_DATA = "agent-runtime-task-data"
DEV23_TASK_DATA = (Path(__file__).parent / "fixtures/operator_skills_dev23" / f"{TASK_DATA}.SKILL.md").read_bytes()


def _dev23_root(root, *, task_data=DEV23_TASK_DATA, recorded=True):
    """A root as 0.2.0.dev23 setup left it: the three current operator Skills plus its task-data Skill."""
    setup.setup_runtime(root)
    state_path = root / ".runtime/setup.json"
    state = json.loads(state_path.read_text())
    for host in HOSTS:
        path = root / host / "skills" / TASK_DATA / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(task_data)
    if recorded:
        state["skill_sha256"][TASK_DATA] = _digest(task_data)
    state_path.write_text(json.dumps(state, sort_keys=True, indent=2) + "\n")
    return root


@pytest.mark.deterministic
@pytest.mark.parametrize("recorded", [True, False])
def test_the_dev23_task_data_skill_is_retired_and_the_operator_skills_stay(tmp_path, recorded):
    root = _dev23_root(tmp_path, recorded=recorded)
    operators = {path: body for path, body in _files(root).items() if TASK_DATA not in path and "setup.json" not in path}
    written = setup.setup_runtime(root)
    assert {Path(path).relative_to(root).as_posix() for path in written} == {
        *(f"{host}/skills/{TASK_DATA}/SKILL.md" for host in HOSTS), ".runtime/setup.json"}
    assert not any((root / host / "skills" / TASK_DATA).exists() for host in HOSTS)
    assert {path: body for path, body in _files(root).items() if "setup.json" not in path} == operators
    state = json.loads((root / ".runtime/setup.json").read_text())
    assert state["skill_sha256"] == {name: _digest(_packaged(name)) for name in (NEW, REGISTRATION, USAGE)}
    assert setup.setup_runtime(root) == ()


@pytest.mark.deterministic
def test_a_task_data_skill_with_its_recorded_hash_is_removed(tmp_path):
    body = b"---\nname: agent-runtime-task-data\n---\ninstalled and recorded by an earlier setup\n"
    root = _dev23_root(tmp_path, task_data=body)
    setup.setup_runtime(root)
    assert not any((root / host / "skills" / TASK_DATA).exists() for host in HOSTS)


@pytest.mark.deterministic
def test_a_locally_changed_task_data_skill_is_kept_and_blocks_every_write(tmp_path):
    root = _dev23_root(tmp_path)
    (root / ".agents/skills" / TASK_DATA / "SKILL.md").write_bytes(DEV23_TASK_DATA + b"\nlocal project notes\n")
    before = _files(root)
    with pytest.raises(ValueError, match="local content in a retired Skill"):
        setup.setup_runtime(root)
    assert _files(root) == before
