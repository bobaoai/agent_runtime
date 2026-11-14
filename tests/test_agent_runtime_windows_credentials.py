"""Native credential-copy behavior uses only synthetic, opaque authentication bytes."""
from contextlib import nullcontext
from pathlib import Path
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time

import pytest

from agent_runtime.invocation import invocation_codex_environment as private
from agent_runtime.invocation.invocation_host_platform_selection import HOST_PLATFORM
from agent_runtime.invocation import invocation_process_execution as processes

pytestmark = [pytest.mark.deterministic, pytest.mark.skipif(sys.platform != "win32", reason="native Windows credential copy")]


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "synthetic_auth"
    path.write_bytes(b"\x00\xffopaque synthetic authentication; not JSON")
    return path


@pytest.fixture
def allocations(monkeypatch):
    original = HOST_PLATFORM.create_private_directory
    values = []
    def create(**kwargs):
        result = original(**kwargs)
        values.append(result)
        return result
    monkeypatch.setattr(HOST_PLATFORM, "create_private_directory", create)
    return values


def dispose_test_state(state):
    state = Path(state).resolve(strict=True)
    assert state.parent == Path(tempfile.gettempdir()).resolve()
    assert state.name.startswith("agent-runtime-codex-state-")
    shutil.rmtree(state)


def make_external(tmp_path):
    folder = tmp_path / "external_auth_directory"
    folder.mkdir()
    (folder / "auth.json").write_bytes(b"\x00EXTERNAL synthetic authentication; not parsed\xff")
    (folder / "sentinel.bin").write_bytes(b"\x00EXTERNAL synthetic sentinel\xff")
    return folder


def folder_bytes(folder):
    return {entry.name: entry.read_bytes() for entry in sorted(Path(folder).iterdir())}


def mount_in_place(directory, target):
    """Make an existing empty directory a mount point without changing its file identity.

    The handle requests only attribute access, which share modes do not restrict.
    """
    import ctypes as c
    from ctypes import wintypes as w
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    kernel.CreateFileW.restype = w.HANDLE
    kernel.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID, w.DWORD,
                                       c.POINTER(w.DWORD), w.LPVOID]
    kernel.DeviceIoControl.restype = w.BOOL
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.CreateFileW(str(directory), 0x100 | 0x80, 7, None, 3, 0x02200000, None)
    if handle == c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        substitute = ("\\??\\" + str(target)).encode("utf-16-le")
        printed = str(target).encode("utf-16-le")
        body = struct.pack("<HHHH", 0, len(substitute), len(substitute) + 2, len(printed))
        body += substitute + b"\0\0" + printed + b"\0\0"
        payload = struct.pack("<LHH", 0xA0000003, len(body), 0) + body
        data, returned = c.create_string_buffer(payload, len(payload)), w.DWORD()
        if not kernel.DeviceIoControl(handle, 0x000900A4, data, len(payload), None, 0, c.byref(returned), None):
            raise c.WinError(c.get_last_error())
    finally:
        kernel.CloseHandle(handle)


def create_junction(link, target):
    import _winapi
    _winapi.CreateJunction(str(target), str(link))


def remove_test_junction(path):
    path = Path(path)
    assert path.is_junction()
    os.rmdir(path)  # Removes the mount point itself, never its target.


def test_opaque_copy_refresh_and_metadata_outside_environment(tmp_path, source):
    before = source.read_bytes()
    states = []
    for _ in range(2):
        with private.prepare_codex_environment(workspace_root=tmp_path/"workspace", auth_file=source,
                source_environment={"OPENAI_API_KEY":"SYNTHETIC_SECRET", **os.environ}) as environment:
            state = Path(environment["CODEX_HOME"])
            states.append(state)
            target = state/"auth.json"
            assert target.is_file() and not target.is_symlink()
            assert target.read_bytes() == before
            assert environment.credential_source == source
            assert "credential_source" not in environment and "OPENAI_API_KEY" not in environment
            target.write_bytes(b"synthetic refreshed copy")
        assert not state.exists() and source.read_bytes() == before
    assert states[0] != states[1]


def test_explicit_home_and_provider_source_selection(tmp_path, source):
    home = tmp_path/"home"
    (home/".codex").mkdir(parents=True)
    (home/".codex/auth.json").write_bytes(b"HOME_SOURCE")
    for explicit, values, expected in [
        (source, {"CODEX_HOME":str(tmp_path/"missing"), "HOME":str(home)}, source),
        (None, {"HOME":str(home)}, home/".codex/auth.json"),
        (None, {"CODEX_HOME":str(source.parent)}, source.parent/"auth.json"),
    ]:
        if expected.name == "auth.json" and not expected.exists():
            expected.write_bytes(b"EXPLICIT_PROVIDER_SOURCE")
        with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",
                auth_file=explicit, source_environment=values) as environment:
            assert (Path(environment["CODEX_HOME"])/"auth.json").read_bytes() == expected.read_bytes()
            assert environment.credential_source == expected
    with pytest.raises(FileNotFoundError):
        with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",
                source_environment={"CODEX_HOME":str(tmp_path/"missing"),"HOME":str(home)}):
            pytest.fail("fallback was used")


@pytest.mark.parametrize("outcome", ["ok", "nonzero", "timeout", "cancel"])
def test_real_child_copy_cleanup_after_known_completion(tmp_path, source, outcome):
    before = source.read_bytes()
    with private.prepare_codex_environment(workspace_root=tmp_path/"workspace", auth_file=source,
            source_environment=dict(os.environ)) as environment:
        state = Path(environment["CODEX_HOME"])
        delay = 5 if outcome in {"timeout","cancel"} else 0
        script = ("from pathlib import Path;import os,time,sys;"
            "Path(os.environ['CODEX_HOME'],'auth.json').write_bytes(b'synthetic refresh');"
            f"time.sleep({delay});sys.exit({3 if outcome=='nonzero' else 0})")
        started = time.monotonic()
        controls = {"user_cancel_requested":lambda:time.monotonic()-started>.4} if outcome=="cancel" else {}
        environment.process_stop_confirmed = False
        try:
            result = processes.run_cli_process(argv=[sys._base_executable,"-I","-S","-c",script],
                prompt="",cwd=tmp_path,environment=environment,timeout_seconds=1 if outcome=="timeout" else 8,**controls)
            environment.process_stop_confirmed = True
            assert result.returncode == (3 if outcome=="nonzero" else 0)
            assert outcome in {"ok","nonzero"}
        except (processes.CliProcessError, processes.CliProcessTimeout, processes.CliProcessInterrupted) as error:
            environment.process_stop_confirmed = error.cleanup_error is None
            assert outcome in {"timeout","cancel"} and error.cleanup_error is None
            assert before not in error.stdout_bytes + error.stderr_bytes
    assert not state.exists() and source.read_bytes() == before


def test_unknown_process_cleanup_retains_copy_with_private_diagnostic(tmp_path, source, monkeypatch):
    before=source.read_bytes()
    original=processes.HOST_PLATFORM.stop_cli_process
    def unconfirmed(process):
        original(process)
        raise RuntimeError("synthetic cleanup could not be confirmed")
    state=None
    try:
        with monkeypatch.context() as patch:
            patch.setattr(processes.HOST_PLATFORM,"stop_cli_process",unconfirmed)
            with pytest.raises(private.CodexEnvironmentCleanupError) as retained:
                with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",auth_file=source,
                        source_environment=dict(os.environ)) as environment:
                    state=Path(environment["CODEX_HOME"])
                    environment.process_stop_confirmed=False
                    try:
                        processes.run_cli_process(argv=[sys._base_executable,"-I","-S","-c","pass"],
                            prompt="",cwd=tmp_path,environment=environment,timeout_seconds=5)
                    except processes.CliProcessError as error:
                        assert error.cleanup_error
                        environment.process_stop_confirmed=False
            assert retained.value.recovery_path==state
        assert (state/"auth.json").read_bytes()==before and source.read_bytes()==before
    finally:
        if state is not None and state.exists():dispose_test_state(state)


@pytest.mark.parametrize("fault", ["oversize", "read", "write", "identity", "readback"])
def test_copy_failure_never_launches_and_cleans_owned_partial(tmp_path, source, allocations, monkeypatch, fault):
    from agent_runtime.invocation import invocation_windows_credential_preparation as native
    if fault=="oversize":
        source.write_bytes(b"x"*(native._MAX_BYTES+1))
    before=source.read_bytes()
    with native._file(source) as handle:
        source_id=native._identity(native._info(handle))
    original_read=native._read_chunk
    original_info=native._info
    original_write=native._write_chunk
    if fault=="read":
        monkeypatch.setattr(native,"_read_chunk",lambda *args:b"")
    elif fault=="write":
        def partial(handle, body):
            original_write(handle,body[:1])
            raise OSError("synthetic write refusal")
        monkeypatch.setattr(native,"_write_chunk",partial)
    elif fault=="identity":
        def changed(handle):
            value=original_info(handle)
            if native._identity(value)==source_id and allocations and (allocations[-1]/"auth.json").exists():
                value.index_low ^= 1
            return value
        monkeypatch.setattr(native,"_info",changed)
    elif fault=="readback":
        def corrupted(handle, maximum):
            value=original_read(handle,maximum)
            if value and native._identity(original_info(handle))!=source_id:
                return bytes([value[0]^1])+value[1:]
            return value
        monkeypatch.setattr(native,"_read_chunk",corrupted)
    with pytest.raises(OSError) as failure:
        with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",auth_file=source,source_environment={}):
            pytest.fail("unverified copy was accepted")
    assert all(not path.exists() for path in allocations)
    assert source.read_bytes()==before and "opaque synthetic" not in str(failure.value)


def test_source_write_is_denied_during_native_copy(tmp_path, source, monkeypatch):
    from agent_runtime.invocation import invocation_windows_credential_preparation as native
    original=native._write_chunk
    refused=[]
    def attempt_write(handle,body):
        with pytest.raises(PermissionError):
            source.write_bytes(b"must not replace source")
        refused.append(True)
        original(handle,body)
    monkeypatch.setattr(native,"_write_chunk",attempt_write)
    before=source.read_bytes()
    with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",auth_file=source,source_environment={}) as environment:
        assert (Path(environment["CODEX_HOME"])/"auth.json").read_bytes()==before
    assert refused and source.read_bytes()==before


def test_junction_source_ancestor_is_refused_before_copy(tmp_path, source, allocations):
    alias=tmp_path/"alias"
    subprocess.run(["cmd","/c","mklink","/J",str(alias),str(source.parent)],check=True,capture_output=True)
    try:
        with pytest.raises(OSError):
            with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",
                    auth_file=alias/source.name,source_environment={}):
                pytest.fail("reparse ancestor accepted")
        assert all(not path.exists() for path in allocations)
    finally:alias.rmdir()


@pytest.mark.parametrize("kind", ["directory", "readonly", "unconfirmed"])
def test_unsafe_copy_disposal_retains_state(tmp_path,source,kind):
    state=None
    try:
        with pytest.raises(private.CodexEnvironmentCleanupError):
            with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",auth_file=source,source_environment={}) as environment:
                state=Path(environment["CODEX_HOME"]);target=state/"auth.json"
                if kind=="directory":
                    target.unlink();target.mkdir()
                elif kind=="readonly":target.chmod(stat.S_IREAD)
                else:environment.process_stop_confirmed=False
        assert state.is_dir() and source.is_file()
    finally:
        if state is not None and state.exists():
            target=state/"auth.json"
            if kind=="readonly":target.chmod(stat.S_IREAD|stat.S_IWRITE)
            dispose_test_state(state)


@pytest.mark.parametrize("stop", ["confirmed", "unconfirmed"])
def test_invocation_moving_state_with_its_copy_is_reported_not_disposed(tmp_path, source, monkeypatch, stop):
    """A real child renames CODEX_HOME with its copy and leaves nothing at the allocated path."""
    before = source.read_bytes()
    original = processes.HOST_PLATFORM.stop_cli_process
    def unconfirmed(process):
        original(process)
        raise RuntimeError("synthetic cleanup could not be confirmed")
    script = "import os;state=os.environ['CODEX_HOME'];os.rename(state,state+'-moved')"
    state = moved = None
    try:
        with monkeypatch.context() as patch:
            if stop == "unconfirmed":
                patch.setattr(processes.HOST_PLATFORM, "stop_cli_process", unconfirmed)
            with pytest.raises(private.CodexEnvironmentCleanupError) as retained:
                with private.prepare_codex_environment(workspace_root=tmp_path / "workspace", auth_file=source,
                                                       source_environment=dict(os.environ)) as environment:
                    state = Path(environment["CODEX_HOME"])
                    moved = state.with_name(state.name + "-moved")
                    environment.process_stop_confirmed = False
                    try:
                        result = processes.run_cli_process(argv=[sys._base_executable, "-I", "-S", "-c", script],
                            prompt="", cwd=tmp_path, environment=environment, timeout_seconds=8)
                        assert result.returncode == 0
                        environment.process_stop_confirmed = True
                    except processes.CliProcessError as error:
                        assert error.cleanup_error is not None
                        environment.process_stop_confirmed = False
                    assert environment.process_stop_confirmed is (stop == "confirmed")
                    assert not os.path.lexists(state) and (moved / "auth.json").read_bytes() == before
        assert retained.value.recovery_path == state and "allocated path" in str(retained.value.__cause__)
        assert not os.path.lexists(state)
        assert (moved / "auth.json").read_bytes() == before and source.read_bytes() == before
    finally:
        if moved is not None and moved.exists():
            dispose_test_state(moved)


def test_copy_conflict_preserves_target_and_source(tmp_path,source):
    target=tmp_path/"existing"
    target.write_bytes(b"existing target")
    with pytest.raises(OSError):
        HOST_PLATFORM.mount_codex_credential(source,target)
    assert target.read_bytes()==b"existing target"
    assert source.read_bytes().startswith(b"\x00\xff")


def test_selected_source_locations_are_preserved(tmp_path,source):
    from agent_runtime.invocation.invocation_codex_module_invocation import codex_auth_directories
    with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",auth_file=source,source_environment={}) as environment:
        assert source.parent in codex_auth_directories(environment.credential_source)
        assert Path(environment["CODEX_HOME"]) not in codex_auth_directories(environment.credential_source)


def test_replaced_private_root_is_preserved(tmp_path, source):
    state=moved=None
    try:
        with pytest.raises(private.CodexEnvironmentCleanupError):
            with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",auth_file=source,source_environment={}) as environment:
                state=Path(environment["CODEX_HOME"])
                moved=state.with_name(state.name+"-moved")
                state.rename(moved)
                state.mkdir()
                (state/"replacement").write_bytes(b"keep replacement")
        assert (state/"replacement").read_bytes()==b"keep replacement"
        assert (moved/"auth.json").read_bytes()==source.read_bytes()
    finally:
        for owned in (state,moved):
            if owned is not None and owned.exists():dispose_test_state(owned)


@pytest.mark.parametrize("redirect", ["original", "external"])
def test_in_place_junction_private_root_is_retained_without_touching_targets(tmp_path, redirect):
    provider = tmp_path / "provider"
    provider.mkdir()
    source = provider / "auth.json"
    source.write_bytes(b"\x00ORIGINAL synthetic authentication; not parsed\xff")
    (provider / "sentinel.bin").write_bytes(b"\x00ORIGINAL synthetic sentinel\xff")
    external = make_external(tmp_path)
    before = {folder: folder_bytes(folder) for folder in (provider, external)}
    state = None
    try:
        with pytest.raises(private.CodexEnvironmentCleanupError) as retained:
            with private.prepare_codex_environment(workspace_root=tmp_path / "workspace", auth_file=source,
                                                   source_environment={}) as environment:
                state = Path(environment["CODEX_HOME"])
                allocated = os.lstat(state)
                (state / "auth.json").unlink()
                mount_in_place(state, provider if redirect == "original" else external)
                converted = os.lstat(state)
                # The predecessor cleanup compared only this identity and is_symlink.
                assert (converted.st_dev, converted.st_ino) == (allocated.st_dev, allocated.st_ino)
                assert not state.is_symlink() and state.is_junction()
        assert retained.value.recovery_path == state and state.is_junction()
        assert {folder: folder_bytes(folder) for folder in (provider, external)} == before
    finally:
        if state is not None and state.is_junction():
            remove_test_junction(state)
    assert {folder: folder_bytes(folder) for folder in (provider, external)} == before


@pytest.mark.parametrize("attack", ["rename_to_junction", "in_place_reparse"])
def test_root_replacement_after_validation_cannot_redirect_credential_disposal(tmp_path, source, monkeypatch, attack):
    from agent_runtime.invocation import invocation_windows_host_operation as host
    external = make_external(tmp_path)
    before_external, before_source = folder_bytes(external), source.read_bytes()
    original = host.remove_authentication
    observed, state = {}, None

    def replace_after_root_validation(*args, **kwargs):
        if attack == "rename_to_junction":
            moved = state.with_name(state.name + "-moved")
            try:
                os.rename(state, moved)
            except PermissionError as refused:
                observed["rename_refused"] = refused.winerror
            else:
                observed["moved"] = moved
                create_junction(state, external)
        else:
            (state / "auth.json").unlink()
            mount_in_place(state, external)
            observed["converted"] = state.is_junction()
        return original(*args, **kwargs)

    monkeypatch.setattr(host, "remove_authentication", replace_after_root_validation)
    expected = pytest.raises(private.CodexEnvironmentCleanupError) if attack == "in_place_reparse" else nullcontext()
    try:
        with expected:
            with private.prepare_codex_environment(workspace_root=tmp_path / "workspace", auth_file=source,
                                                   source_environment={}) as environment:
                state = Path(environment["CODEX_HOME"])
        if attack == "rename_to_junction":
            # The held root refuses rename, so normal disposal of the owned copy proceeds.
            assert observed == {"rename_refused": 32} and not os.path.lexists(state)
        else:
            assert observed == {"converted": True} and state.is_junction()
        assert folder_bytes(external) == before_external and source.read_bytes() == before_source
    finally:
        if state is not None and state.is_junction():
            remove_test_junction(state)
        moved = observed.get("moved")
        if moved is not None and moved.exists():
            dispose_test_state(moved)
    assert folder_bytes(external) == before_external and source.read_bytes() == before_source


@pytest.mark.parametrize("attack", ["rename_to_junction", "in_place_reparse"])
def test_nested_replacement_during_state_disposal_is_retained_without_following(tmp_path, source, monkeypatch, attack):
    from agent_runtime.invocation import invocation_windows_directory_preparation as native
    external = make_external(tmp_path)
    before_external, before_source = folder_bytes(external), source.read_bytes()
    moved, attacked, state = tmp_path / "moved_sessions", [], None
    if attack == "rename_to_junction":
        original_open = native.open_child
        def replace_before_open(parent, name, *, directory):
            if name == "sessions" and not attacked:
                os.rename(state / "sessions", moved)
                create_junction(state / "sessions", external)
                attacked.append(name)
            return original_open(parent, name, directory=directory)
        monkeypatch.setattr(native, "open_child", replace_before_open)
    else:
        original_remove = native._remove_contents
        def convert_held_child(handle, depth):
            if depth == 1 and not attacked:
                (state / "sessions" / "rollout.jsonl").unlink()
                mount_in_place(state / "sessions", external)
                attacked.append(depth)
            return original_remove(handle, depth)
        monkeypatch.setattr(native, "_remove_contents", convert_held_child)
    try:
        with pytest.raises(private.CodexEnvironmentCleanupError) as retained:
            with private.prepare_codex_environment(workspace_root=tmp_path / "workspace", auth_file=source,
                                                   source_environment={}) as environment:
                state = Path(environment["CODEX_HOME"])
                (state / "sessions").mkdir()
                (state / "sessions" / "rollout.jsonl").write_bytes(b"synthetic session record")
        assert attacked and retained.value.recovery_path == state
        assert (state / "sessions").is_junction() and not (state / "auth.json").exists()
        assert folder_bytes(external) == before_external and source.read_bytes() == before_source
        if attack == "rename_to_junction":
            assert (moved / "rollout.jsonl").read_bytes() == b"synthetic session record"
    finally:
        if state is not None and os.path.lexists(state / "sessions") and (state / "sessions").is_junction():
            remove_test_junction(state / "sessions")
        if state is not None and state.exists():
            dispose_test_state(state)
    assert folder_bytes(external) == before_external and source.read_bytes() == before_source


def test_owned_nested_state_and_refreshed_copy_are_removed_through_handles(tmp_path, source):
    before = source.read_bytes()
    with private.prepare_codex_environment(workspace_root=tmp_path / "workspace", auth_file=source,
                                           source_environment={}) as environment:
        state = Path(environment["CODEX_HOME"])
        (state / "auth.json").write_bytes(b"synthetic refreshed private copy")
        nested = state / "sessions" / "2026" / "11"
        nested.mkdir(parents=True)
        (nested / "rollout.jsonl").write_bytes(b"synthetic session record")
        (state / "log").mkdir()
        (state / "log" / "codex.log").write_bytes(b"synthetic log")
        (state / "empty").mkdir()
    assert not os.path.lexists(state) and source.read_bytes() == before


@pytest.mark.parametrize("entry", ["auth_hard_link", "nested_hard_link", "nested_junction", "nested_readonly"])
def test_unconfirmable_state_entries_are_retained_without_touching_targets(tmp_path, source, entry):
    external = make_external(tmp_path)
    before_external, before_source = folder_bytes(external), source.read_bytes()
    state = None
    try:
        with pytest.raises(private.CodexEnvironmentCleanupError) as retained:
            with private.prepare_codex_environment(workspace_root=tmp_path / "workspace", auth_file=source,
                                                   source_environment={}) as environment:
                state = Path(environment["CODEX_HOME"])
                if entry == "auth_hard_link":
                    (state / "auth.json").unlink()
                    os.link(source, state / "auth.json")
                elif entry == "nested_hard_link":
                    os.link(external / "sentinel.bin", state / "sentinel.bin")
                elif entry == "nested_junction":
                    create_junction(state / "linked", external)
                else:
                    (state / "readonly.bin").write_bytes(b"synthetic read-only state")
                    (state / "readonly.bin").chmod(stat.S_IREAD)
        assert retained.value.recovery_path == state and state.is_dir()
        assert folder_bytes(external) == before_external and source.read_bytes() == before_source
    finally:
        if state is not None and state.exists():
            for name in ("auth.json", "sentinel.bin"):
                if entry.endswith("hard_link") and os.path.lexists(state / name):
                    os.unlink(state / name)  # Removes only this extra name of a synthetic file.
            if os.path.lexists(state / "linked"):
                remove_test_junction(state / "linked")
            if os.path.lexists(state / "readonly.bin"):
                (state / "readonly.bin").chmod(stat.S_IREAD | stat.S_IWRITE)
            dispose_test_state(state)
    assert folder_bytes(external) == before_external and source.read_bytes() == before_source


