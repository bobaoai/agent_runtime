"""Native credential-copy behavior uses only synthetic, opaque authentication bytes."""
from pathlib import Path
import os
import shutil
import stat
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
    original=processes._stop_process_group
    def unconfirmed(process):
        original(process)
        raise RuntimeError("synthetic cleanup could not be confirmed")
    state=None
    try:
        with monkeypatch.context() as patch:
            patch.setattr(processes,"_stop_process_group",unconfirmed)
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


def test_removed_copy_and_removed_state_do_not_suppress_body_failure(tmp_path,source):
    with pytest.raises(ValueError,match="caller failure"):
        with private.prepare_codex_environment(workspace_root=tmp_path/"workspace",auth_file=source,source_environment={}) as environment:
            state=Path(environment["CODEX_HOME"])
            (state/"auth.json").unlink()
            state.rmdir()
            raise ValueError("caller failure")
    assert source.is_file()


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


