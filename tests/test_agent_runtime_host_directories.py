"""Host directory controls use real OS access control and synthetic state."""
from pathlib import Path
import os
import subprocess
import sys

import pytest

from agent_runtime.invocation import invocation_host_platform_selection as selection


pytestmark = pytest.mark.deterministic


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows ACL")
def test_windows_private_dacl_and_child_inheritance(tmp_path):
    from agent_runtime.invocation import invocation_windows_directory_preparation as native
    directory = selection.HOST_PLATFORM.create_private_directory(prefix="private-", parent=tmp_path)
    try:
        protected, entries = native.inspect_directory(directory)
        expected = {native.current_user_sid(), "S-1-5-18", "S-1-5-32-544"}
        assert protected and {row[0] for row in entries} == expected
        assert all(mask == 0x1F01FF and flags == 3 for _, mask, flags in entries)
        child = directory / "child"
        child.mkdir()
        child_protected, inherited = native.inspect_directory(child)
        assert {row[0] for row in inherited} == expected
        assert all(mask == 0x1F01FF and flags & 0x10 for _, mask, flags in inherited)
        child.rmdir()
    finally:
        directory.rmdir()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows ACL")
@pytest.mark.parametrize("failure", ["assignment", "readback"])
def test_directory_setup_failure_does_not_return_or_keep_ready_state(tmp_path, monkeypatch, failure):
    from agent_runtime.invocation import invocation_windows_directory_preparation as native
    if failure == "assignment":
        monkeypatch.setattr(native, "_set", lambda *args: 5)
    else:
        monkeypatch.setattr(native, "_security_view", lambda handle: (False, ()))
    with pytest.raises(OSError):
        native.create_private_directory(prefix="refused-", parent=tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows junction")
def test_reparse_target_is_rejected_without_changing_target_acl(tmp_path):
    from agent_runtime.invocation import invocation_windows_directory_preparation as native
    target = tmp_path / "target"
    target.mkdir()
    before = native.inspect_directory(target)
    link = tmp_path / "junction"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    try:
        with pytest.raises(OSError, match="ordinary directory"):
            native.protect_directory(link)
        assert native.inspect_directory(target) == before
    finally:
        link.rmdir()
        target.rmdir()


def test_common_directory_lifecycle_and_error_cleanup(tmp_path):
    for fail_body in (False, True):
        created = None
        try:
            with selection.private_temporary_directory(prefix="lifecycle-", parent=tmp_path) as directory:
                created = directory
                assert directory.parent == tmp_path and directory.is_absolute()
                (directory / "synthetic").write_text("owned")
                if fail_body:
                    raise ValueError("synthetic caller failure")
        except ValueError:
            assert fail_body
        assert created is not None and not created.exists()


def test_common_cleanup_preserves_replaced_directory(tmp_path):
    relocated = None
    with pytest.raises(OSError, match="replaced"):
        with selection.private_temporary_directory(prefix="replacement-", parent=tmp_path) as directory:
            relocated = directory.with_name(directory.name + "-original")
            directory.rename(relocated)
            directory.mkdir()
            (directory / "keep").write_text("foreign replacement")
    assert (directory / "keep").read_text() == "foreign replacement"
    (directory / "keep").unlink()
    directory.rmdir()
    relocated.rmdir()


def test_unsupported_host_refuses_new_operations():
    unsupported = selection.UnsupportedHostPlatform()
    for call in (lambda: unsupported.create_private_directory(prefix="x"),
                 unsupported.protected_read_roots, unsupported.credential_locations,
                 lambda: unsupported.provider_environment({}, ()),
                 lambda: unsupported.private_directory_identity(None),
                 lambda: unsupported.mount_codex_credential(None, None),
                 lambda: unsupported.remove_codex_state(None, None, None, mounted=True, process_stopped=True)):
        with pytest.raises(selection.UnsupportedHostError):
            call()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows environment")
def test_windows_environment_only_adds_host_startup_keys():
    source = {"systemroot": r"C:\Windows", "USERPROFILE": r"C:\Users\Synthetic",
        "COMSPEC": r"C:\Windows\System32\cmd.exe", "LANG": "en_US.UTF-8",
        "OPENAI_API_KEY": "synthetic-private", "UNRELATED_SECRET": "synthetic-private",
        "CODEX_HOME": r"C:\wrong-provider-state"}
    result = selection.HOST_PLATFORM.provider_environment(source, {"LANG"})
    assert set(result) == {"systemroot", "USERPROFILE", "COMSPEC", "LANG"}
    assert "synthetic-private" not in repr(result)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths")
def test_windows_native_protected_locations_and_temp_root():
    import tempfile
    platform = selection.HOST_PLATFORM
    roots = platform.protected_read_roots()
    assert roots and all(path.is_absolute() for path in roots)
    assert Path(tempfile.gettempdir()).resolve() in roots
    credentials = platform.credential_locations()
    assert Path.home().resolve() / ".codex" in credentials
    assert all("Library/Keychains" not in path.as_posix() for path in credentials)
    directory = platform.create_private_directory(prefix="runtime-native-", short_path=True)
    try:
        assert directory.parent == Path(tempfile.gettempdir()).resolve()
    finally:
        directory.rmdir()


def test_posix_environment_and_short_directory_contract_without_native_posix(monkeypatch, tmp_path):
    import importlib.util
    from types import SimpleNamespace
    path = Path(selection.__file__).with_name("invocation_posix_host_operation.py")
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace())
    spec = importlib.util.spec_from_file_location("posix_host_probe", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []
    monkeypatch.setattr(module.tempfile, "mkdtemp", lambda **kwargs: calls.append(kwargs) or str(tmp_path))
    host = module.PosixHostPlatform()
    assert host.create_private_directory(prefix="short-", short_path=True) == tmp_path.resolve()
    assert calls == [{"prefix": "short-", "dir": "/tmp"}]
    assert host.provider_environment({"HOME":"chosen","SECRET":"excluded"}, {"HOME"}) == {"HOME":"chosen"}


def test_posix_state_disposal_keeps_identity_contract_without_native_posix(monkeypatch, tmp_path):
    """Reference cases need POSIX symlinks; the identity and tree rules run on every host."""
    import importlib.util
    from types import SimpleNamespace
    path = Path(selection.__file__).with_name("invocation_posix_host_operation.py")
    monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace())
    spec = importlib.util.spec_from_file_location("posix_host_disposal_probe", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    host = module.PosixHostPlatform()
    state, other = tmp_path / "state", tmp_path / "other"
    (state / "nested").mkdir(parents=True)
    (state / "nested" / "synthetic").write_text("owned")
    other.mkdir()
    identity = host.private_directory_identity(state)
    with pytest.raises(OSError, match="replaced"):
        host.remove_codex_state(None, state, host.private_directory_identity(other), mounted=False,
                                process_stopped=True)
    assert (state / "nested" / "synthetic").read_text() == "owned"
    host.remove_codex_state(None, state, identity, mounted=False, process_stopped=True)
    assert not state.exists() and other.is_dir()
    with pytest.raises(OSError, match="allocated path"):
        host.remove_codex_state(None, state, identity, mounted=True, process_stopped=True)



@pytest.mark.skipif(sys.platform != "win32", reason="native Windows ACL")
def test_setup_cleanup_failure_retains_only_its_new_empty_directory(tmp_path, monkeypatch):
    from agent_runtime.invocation import invocation_windows_directory_preparation as native
    original = Path.rmdir
    with monkeypatch.context() as patch:
        patch.setattr(native, "_set", lambda *args: 5)
        def refuse_owned(path):
            if path.parent == tmp_path:
                raise PermissionError("synthetic cleanup refusal")
            return original(path)
        patch.setattr(Path, "rmdir", refuse_owned)
        with pytest.raises(OSError, match="retained"):
            native.create_private_directory(prefix="retained-", parent=tmp_path)
    remaining = list(tmp_path.iterdir())
    assert len(remaining) == 1 and list(remaining[0].iterdir()) == []
    remaining[0].rmdir()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows junction")
def test_codex_state_parent_junction_inside_workspace_is_rejected_before_mount(tmp_path, monkeypatch):
    from agent_runtime.invocation import invocation_windows_directory_preparation as native
    from agent_runtime.invocation.invocation_codex_environment import prepare_codex_environment
    workspace = tmp_path / "workspace"
    actual_temp = workspace / "temporary"
    actual_temp.mkdir(parents=True)
    alias = tmp_path / "temporary_alias"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(actual_temp)], check=True, capture_output=True)
    source = tmp_path / "synthetic_auth.json"
    source.write_text("synthetic opaque authentication")
    original = native.tempfile.mkdtemp
    def through_alias(**kwargs):
        return original(prefix=kwargs["prefix"], dir=alias)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(native.tempfile, "mkdtemp", through_alias)
            patch.setattr(Path, "symlink_to", lambda *a, **kw: pytest.fail("credential mount must not start"))
            with pytest.raises(ValueError, match="cleanup tree"):
                with prepare_codex_environment(workspace_root=workspace, auth_file=source, source_environment={}):
                    pytest.fail("private state inside the workspace was accepted")
        assert list(actual_temp.iterdir()) == []
        assert source.read_text() == "synthetic opaque authentication"
    finally:
        alias.rmdir()

