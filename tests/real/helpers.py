"""Shared anti-hallucination helpers, assertions, and project builders for real CLI tests."""

from __future__ import annotations

import base64
import ctypes
from dataclasses import dataclass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any
import uuid

import pytest

from agent_runtime import setup_runtime, inspect_test_run_record
from agent_runtime.definitions import json_bytes

REPO_ROOT = Path(__file__).resolve().parents[2]
ALL_PROVIDERS = ("claude_cli", "codex_cli", "antigravity_cli")
MCP_SERVER_SCRIPT = REPO_ROOT / "tests" / "runtime" / "fixtures" / "mcp_server.py"


class LaunchObserver:
    """Observe the real process boundary, then call the real runner unchanged."""

    def __call__(self, **kwargs):
        from agent_runtime.invocation.invocation_process_execution import run_cli_process
        argv = kwargs["argv"]
        if "--version" not in argv and not ("mcp" in argv and "list" in argv):
            self.argv = list(argv)
            self.stdin_sha256 = hashlib.sha256(kwargs["prompt"].encode()).hexdigest()
            self.files = {}
            for flag in ("--mcp-config", "--output-schema", "--json-schema", "--settings"):
                if flag in argv:
                    value = argv[argv.index(flag) + 1]
                    if not value.startswith("{"):
                        self.files[value] = Path(value).read_bytes()
            if "--agent" in argv:
                path = kwargs["cwd"] / ".agents/agents/agent-runtime-task.md"
                self.files[str(path)] = path.read_bytes()
        return run_cli_process(**kwargs)

    def assert_matches(self, record):
        from agent_runtime import inspect_test_run_record
        launch = record["launch"]
        assert launch["check"] == {"status": "matched", "differences": []}
        assert launch["dispatch"] == "attempted"
        assert launch["argv"] == self.argv and launch["redactions"] == []
        assert launch["argv_sha256"] == hashlib.sha256(json_bytes(self.argv)).hexdigest()
        assert launch["parsed"]["stdin_sha256"] == self.stdin_sha256
        for row in launch["files"]:
            body = self.files[row["path"]]
            assert not row["redacted"] and row["content"] == body.decode("utf-8")
            assert row["sha256"] == hashlib.sha256(body).hexdigest()
        assert inspect_test_run_record(record["record_path"], view="launch")["launch"] == launch


@dataclass(frozen=True)
class RealProviderConfig:
    transport: str
    program: Path
    model: str
    effort: str
    source: str


def fresh_nonce(prefix: str = "nonce") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def assert_completed_record(
    record: dict[str, Any],
    *,
    transport: str,
    requested_model: str,
    expect_sealed: bool = True,
) -> None:
    """Assert Runtime-level technical contract facts on a real completed run."""
    assert record["status"] == "completed", f"Run did not complete: {record.get('failure_detail')}"
    assert record["failure_detail"] is None
    assert record["transport"] == transport
    assert record["model"] == requested_model
    assert record["configuration"]["sandbox_enabled"] is False
    assert record["output"] is not None and isinstance(record["output"], dict)

    # Process & stream evidence
    proc = record["process"]
    assert proc["stop_confirmed"] is True, f"stop not confirmed: {proc}"
    assert proc["exit_code"] == 0, f"unexpected exit_code: {proc}"
    assert proc["cleanup_error"] is None, f"cleanup_error: {proc}"
    assert proc["output_streams_closed"] is True, f"streams not closed: {proc}"

    # Raw stdout bytes must be preserved and decodable as base64
    attempt_log = record["execution_log"]["attempts"][0]["provider_log"]
    raw_stdout = base64.b64decode(attempt_log["raw_streams"]["stdout"]["data"])
    assert len(raw_stdout) > 0, "real CLI captured empty stdout"
    trace = record["tool_trace"]
    assert trace["schema_version"] == "runtime_tool_trace_v2"
    assert inspect_test_run_record(record, view="tools")["tools"] == trace
    assert trace["attempts"][0]["capture"]["stdout"]["byte_count"] == len(raw_stdout)
    if transport == "claude_cli":
        import json
        events = [json.loads(line) for line in raw_stdout.splitlines() if line.strip()]
        initial = next(event for event in events if event.get("type") == "system" and event.get("subtype") == "init")
        actual = trace["attempts"][0]["initializations"][0]
        for key in ("model", "tools", "mcp_servers", "skills", "plugins"):
            assert actual[key] == initial.get(key), key
        terminal = next(event for event in events if event.get("type") == "result")
        assert trace["attempts"][0]["usage_events"][-1]["model_usage"] == terminal.get("modelUsage")

    # Reported usage must be non-empty and carry at least one positive token count
    usage = record.get("usage")
    assert isinstance(usage, dict) and usage, f"missing reported usage: {usage!r}"
    assert record.get("usage_format") == "normalized_tokens_v1", record.get("usage_format")
    expected_keys = {
        "input_tokens",
        "ordinary_input_tokens",
        "cache_read_tokens",
        "cache_creation_tokens",
        "output_tokens",
    }
    assert set(usage) == expected_keys, f"unexpected normalized usage keys: {usage!r}"
    for key, value in usage.items():
        assert value is None or (type(value) is int and value >= 0), f"invalid usage[{key!r}]={value!r}"
    assert isinstance(attempt_log.get("raw_usage"), dict), f"missing raw_usage in provider_log: {attempt_log!r}"
    numeric_tokens = [
        v for k, v in usage.items()
        if isinstance(v, int) and not isinstance(v, bool) and "token" in k.lower() and v > 0
    ]
    assert numeric_tokens, f"usage contains no positive token count: {usage!r}"

    # Model identity check where the CLI natively reports it
    observed = record.get("observed_model")
    if transport == "antigravity_cli":
        assert observed == requested_model, f"observed_model={observed!r} != {requested_model!r}"
    elif transport == "claude_cli":
        assert isinstance(observed, str) and observed.removesuffix("[1m]") == requested_model.removesuffix("[1m]"), (
            f"Claude observed_model={observed!r} != {requested_model!r}"
        )

    # Attempt workspace sealing & persisted record parity (record_path == attempt/archive/execution_record.json)
    ws = record["attempt_workspaces"][0]
    assert Path(ws["workspace_path"]).is_dir()
    if expect_sealed:
        assert ws["sealed"] is True, f"workspace not sealed: {ws}"
    record_file = Path(record["record_path"])
    assert record_file.is_file()
    if ws.get("archive_path"):
        archive_file = Path(ws["archive_path"])
        assert archive_file.is_file(), f"missing attempt archive copy: {archive_file}"
        assert archive_file.read_bytes() == record_file.read_bytes(), (
            "attempt/archive/execution_record.json drifted from canonical record_path"
        )


def configure_local_mcp(
    root: Path,
    *,
    transport: str,
    servers: dict[str, dict[str, Any]],
) -> Path:
    """Write explicit host MCP connection definitions into root/.runtime/config.json."""
    setup_runtime(root)
    config_path = root / ".runtime" / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    mcp_servers = dict(config.get("mcp_servers") or {})
    entries: dict[str, Any] = {}
    for name, spec in servers.items():
        script_path = Path(spec["script"]).resolve() if "script" in spec else MCP_SERVER_SCRIPT.resolve()
        if "args" in spec:
            args = [str(script_path), *[str(a) for a in spec["args"]]]
        else:
            args = [str(script_path), "--value", spec["value"], "--audit", str(Path(spec["audit"]).resolve())]
        native: dict[str, Any] = {
            "command": sys.executable,
            "args": args,
        }
        if transport == "claude_cli":
            native["type"] = "stdio"
        else:
            native["default_tools_approval_mode"] = "approve"
        if "extra_config" in spec:
            native.update(spec["extra_config"])
        entries[name] = {
            "config": native,
            "environment_keys": list(spec.get("environment_keys", ())),
        }
    mcp_servers[transport] = entries
    config["mcp_servers"] = mcp_servers
    config_path.write_bytes(json_bytes(config))
    return config_path


def read_audit_calls(audit_path: Path) -> list[dict[str, Any]]:
    if not audit_path.is_file():
        return []
    return [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def build_native_proof_project(
    project_dir: Path,
    *,
    suffix: str,
) -> dict[str, Any]:
    """Create a realistic native project with CLAUDE.md/AGENTS.md, Skills, and a project Python script.

    The Skill deliberately uses unambiguous field instructions (never asking the model
    to wrap a JSON object inside a string field) AND requires executing a project-owned
    Python script that leaves an independent execution flag plus deterministic SHA prefix.
    """
    project_dir.mkdir(parents=True, exist_ok=True)
    scripts_dir = project_dir / "scripts"
    scripts_dir.mkdir(exist_ok=True)
    out_dir = project_dir / "out"
    out_dir.mkdir(exist_ok=True)

    # Project Python script computes deterministic combined token and records execution proof
    script_path = scripts_dir / "make_proof.py"
    script_code = f'''"""Project-owned data transform script."""
import hashlib
import json
from pathlib import Path
import sys

marker = sys.argv[1]
suffix = {suffix!r}
combined = f"{{marker}}{{suffix}}"
tag = hashlib.sha256(combined.encode("utf-8")).hexdigest()[:8]
final_token = f"{{combined}}_{{tag}}"

project = Path(__file__).resolve().parents[1]
out_file = project / "out" / "proof.txt"
out_file.parent.mkdir(parents=True, exist_ok=True)
out_file.write_text(final_token + "\\n", encoding="utf-8")
(project / "out" / "script_ran.json").write_text(
    json.dumps({{"marker": marker, "final_token": final_token}}, ensure_ascii=False),
    encoding="utf-8",
)
print(final_token)
'''
    script_path.write_text(script_code, encoding="utf-8")

    instructions = (
        "# Local Proof Project\n\n"
        "For proof tasks in this repository, you MUST follow the `local-proof` skill.\n"
        "When running project Python scripts, invoke `python` (the runtime-provided Python on PATH).\n"
        "Do not access any external or unrelated service.\n"
    )
    for filename in ("CLAUDE.md", "AGENTS.md"):
        (project_dir / filename).write_text(instructions, encoding="utf-8")

    skill_md = (
        "---\n"
        "name: local-proof\n"
        "description: Execute the local proof workflow using the configured probe MCP tool and project Python script.\n"
        "---\n\n"
        "# local-proof\n\n"
        "Follow these exact steps:\n"
        "1. Call the `read_marker` tool from the `probe` MCP server to obtain the marker string.\n"
        "2. Run the project Python script: `python scripts/make_proof.py <marker>`.\n"
        "   The script writes `out/proof.txt` and prints the exact final token string.\n"
        "3. Populate the structured output fields:\n"
        "   - `combined_token`: the exact plain-text token string printed by `make_proof.py` (plain string only, NOT JSON-encoded).\n"
        "   - `proof_relative_path`: `out/proof.txt`.\n"
        "Do not guess the marker or compute the hash manually; you must call both the MCP tool and the script.\n"
    )
    for host_dir in (".claude", ".agents"):
        skill_dir = project_dir / host_dir / "skills" / "local-proof"
        skill_dir.mkdir(parents=True, exist_ok=True)
        (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")

    def expected_token_for(marker: str) -> str:
        combined = f"{marker}{suffix}"
        tag = hashlib.sha256(combined.encode("utf-8")).hexdigest()[:8]
        return f"{combined}_{tag}"

    return {
        "project_dir": project_dir,
        "instructions": instructions,
        "skill_md": skill_md,
        "expected_token_for": expected_token_for,
        "proof_file": out_dir / "proof.txt",
        "script_flag": out_dir / "script_ran.json",
    }


def require_mcp_package() -> None:
    if importlib.util.find_spec("mcp") is None:
        pytest.skip("unverified: 'mcp' package not installed in this Python environment")


def snapshot_runtime_temp_dirs() -> set[str]:
    """Return existing runtime_cli_* / runtime_control_* folder names in the OS temp dir."""
    tmp_root = Path(tempfile.gettempdir())
    if not tmp_root.is_dir():
        return set()
    return {
        entry.name
        for entry in tmp_root.iterdir()
        if entry.name.startswith(("runtime_cli_", "runtime_control_"))
    }


def _process_api():
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.WaitForSingleObject.restype = w.DWORD
    kernel.GetProcessTimes.argtypes = [w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4)]
    kernel.GetProcessTimes.restype = w.BOOL
    kernel.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
    kernel.TerminateProcess.restype = w.BOOL
    return kernel


def _created_at(kernel, handle):
    from ctypes import wintypes as w
    times = [w.FILETIME() for _ in range(4)]
    if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
        raise ctypes.WinError(ctypes.get_last_error())
    return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime


def process_creation_time(pid: int) -> int | None:
    """Capture the native identity while an observed test-owned process exists."""
    if os.name != "nt" or pid <= 0:
        return None
    kernel = _process_api()
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return None
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return _created_at(kernel, handle)
    finally:
        kernel.CloseHandle(handle)


def is_pid_alive(pid: int, *, created_at: int | None = None) -> bool:
    """Check the process signal and, when captured, its creation-time identity."""
    if pid <= 0:
        return False
    if os.name == "nt":
        kernel32 = _process_api()
        handle = kernel32.OpenProcess(0x100000 | 0x1000, False, int(pid))
        if not handle:
            if ctypes.get_last_error() == 87:
                return False
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if created_at is not None and _created_at(kernel32, handle) != created_at:
                return False
            state = kernel32.WaitForSingleObject(handle, 0)
            if state not in (0, 258):
                raise ctypes.WinError(ctypes.get_last_error())
            return state == 258
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def force_kill_pid(pid: int, *, created_at: int | None = None) -> None:
    """Clean only the exact observed test process; never terminate a reused PID."""
    if pid <= 0 or created_at is None:
        return
    if os.name == "nt":
        kernel32 = _process_api()
        handle = kernel32.OpenProcess(0x0001 | 0x1000 | 0x100000, False, int(pid))
        if handle:
            try:
                if _created_at(kernel32, handle) == created_at and kernel32.WaitForSingleObject(handle, 0) == 258:
                    kernel32.TerminateProcess(handle, 1)
                    kernel32.WaitForSingleObject(handle, 3000)
            finally:
                kernel32.CloseHandle(handle)


def write_slow_mcp_server(script_path: Path) -> Path:
    """Create a real local stdio MCP server that spawns a grandchild sleeper and logs both PIDs.

    Used exclusively by R-08 to prove Windows Job Object containment kills the entire
    real process tree (CLI -> MCP server -> grandchild) on timeout.
    """
    code = '''"""Local slow stdio MCP server for real timeout & process-tree containment testing."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from mcp.server.fastmcp import FastMCP

parser = argparse.ArgumentParser()
parser.add_argument("--pids-file", required=True, type=Path)
parser.add_argument("--sleep-seconds", type=int, default=180)
args = parser.parse_args()


def creation_time(pid):
    if os.name != "nt":
        return None
    from ctypes import wintypes as w
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.GetProcessTimes.argtypes = [w.HANDLE, *([ctypes.POINTER(w.FILETIME)] * 4)]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        times = [w.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def _record(payload: dict) -> None:
    args.pids_file.parent.mkdir(parents=True, exist_ok=True)
    args.pids_file.write_text(json.dumps(payload), encoding="utf-8")


_record({"server_pid": os.getpid(), "server_created": creation_time(os.getpid()), "grandchild_pid": None})
server = FastMCP("slow_tree_probe")


@server.tool()
def slow_wait() -> dict:
    """Spawn a long-running grandchild process and block until killed or finished."""
    child = subprocess.Popen(
        [sys.executable, "-c", f"import time; time.sleep({args.sleep_seconds})"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _record({"server_pid": os.getpid(), "server_created": creation_time(os.getpid()),
             "grandchild_pid": child.pid, "grandchild_created": creation_time(child.pid)})
    try:
        child.wait(timeout=args.sleep_seconds)
    finally:
        if child.poll() is None:
            child.terminate()
    return {"status": "finished"}


if __name__ == "__main__":
    server.run(transport="stdio")
'''
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(code, encoding="utf-8")
    return script_path
