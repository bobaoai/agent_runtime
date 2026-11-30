"""Native creation-time containment; all subprocesses belong to this test."""
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
import psutil

from agent_runtime.invocation.invocation_process_execution import run_cli_process

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="native Windows Job creation")


def running(pid):
    from agent_runtime.invocation.invocation_windows_host_operation import _open_process, _close_handle
    from agent_runtime.invocation.invocation_windows_process import _wait
    handle = _open_process(0x100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return _wait(handle, 0) == 258
    finally:
        _close_handle(handle)


@pytest.mark.parametrize("code", [0, 2, 259])
def test_fast_exit_preserves_code_and_diagnostics_without_post_start_assignment(tmp_path, monkeypatch, code):
    from agent_runtime.invocation.invocation_host_platform_selection import HOST_PLATFORM
    def forbidden(process):
        raise AssertionError("post-start Job assignment must not be used")
    monkeypatch.setattr(HOST_PLATFORM, "contain_cli_process", forbidden)
    for _ in range(4):
        result = run_cli_process(argv=[sys.executable, "-c", f"import sys;sys.stderr.buffer.write(b'original diagnostic');sys.exit({code})"],
            prompt="", cwd=tmp_path, timeout_seconds=5, environment=dict(os.environ), contain_process_tree=True)
        assert result.returncode == code and result.stderr_bytes == b"original diagnostic"


def test_natural_root_exit_also_releases_owned_descendants(tmp_path):
    script = "import subprocess,sys;p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);print(p.pid,flush=True)"
    result = run_cli_process(argv=[sys.executable, "-c", script], prompt="", cwd=tmp_path,
        timeout_seconds=5, environment=dict(os.environ), contain_process_tree=True)
    assert result.returncode == 0 and result.output_streams_closed
    child_pid = int(result.stdout.strip())
    # Job accounting reaches zero before Windows finishes retiring every
    # process object; wait for that native signal rather than requiring PID reuse timing.
    deadline = time.monotonic() + 2
    while running(child_pid) and time.monotonic() < deadline:
        time.sleep(.01)
    assert not running(child_pid)


def test_killing_runtime_owner_closes_its_job(tmp_path):
    marker = tmp_path / "owned_child.txt"
    child = f"import os,time;from pathlib import Path;Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(60)"
    driver = ("import os,sys;from pathlib import Path;from agent_runtime.invocation.invocation_process_execution import run_cli_process;"
              f"run_cli_process(argv=[sys.executable,'-c',{child!r}],prompt='',cwd=Path({str(tmp_path)!r}),timeout_seconds=60,"
              "environment=dict(os.environ),contain_process_tree=True)")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src")}
    process = subprocess.Popen([sys.executable, "-B", "-c", driver], env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        assert marker.exists(), "owned process did not start"
        child_pid = int(marker.read_text())
        process.kill()
        process.wait(timeout=5)
        deadline = time.monotonic() + 5
        while running(child_pid) and time.monotonic() < deadline:
            time.sleep(.02)
        assert not running(child_pid)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
