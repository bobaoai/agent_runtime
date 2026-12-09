"""Real native CLI end-to-end test configuration (zero FakeCLI, zero provider mocks).

How to run:
    # Smoke subset (auto-discovers installed native .exe):
    python -B -m pytest -q -rs tests/real -m real_smoke

    # Full real acceptance (see README.md for current collection counts):
    python -B -m pytest -q -rs tests/real

    # Restrict to specific providers:
    $env:AGENT_RUNTIME_REAL_PROVIDERS = "claude_cli,codex_cli"
    python -B -m pytest -q -rs tests/real

    # Save every real record + summary matrix JSON to a directory:
    $env:AGENT_RUNTIME_REAL_EVIDENCE_DIR = ".\\.scratch\\real_evidence"
    python -B -m pytest -q -rs tests/real
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

import pytest

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

from agent_runtime.invocation.invocation_host_platform_selection import HOST_PLATFORM
from agent_runtime.providers import TRANSPORTS
from helpers import ALL_PROVIDERS, REPO_ROOT, RealProviderConfig

_BIN_ENV = {
    "claude_cli": "AGENT_RUNTIME_CLAUDE_BIN",
    "codex_cli": "AGENT_RUNTIME_CODEX_BIN",
    "antigravity_cli": "AGENT_RUNTIME_ANTIGRAVITY_BIN",
}
_MODEL_ENV = {
    "claude_cli": "AGENT_RUNTIME_CLAUDE_MODEL",
    "codex_cli": "AGENT_RUNTIME_CODEX_MODEL",
    "antigravity_cli": "AGENT_RUNTIME_ANTIGRAVITY_MODEL",
}
_EFFORT_ENV = {
    "claude_cli": "AGENT_RUNTIME_CLAUDE_EFFORT",
    "codex_cli": "AGENT_RUNTIME_CODEX_EFFORT",
    "antigravity_cli": "AGENT_RUNTIME_ANTIGRAVITY_EFFORT",
}

_DEFAULT_MODELS = {
    "claude_cli": "claude-sonnet-5-5",
    "codex_cli": "gpt-6-astra",
    "antigravity_cli": "gemini-4-carbon-low",
}
_DEFAULT_EFFORTS = {
    "claude_cli": "low",
    "codex_cli": "low",
    "antigravity_cli": "low",
}


def _discover_native_program(transport: str) -> tuple[Path | None, str]:
    """Locate a real native CLI executable (.exe on Windows). Never substitutes a fake."""
    env_key = _BIN_ENV[transport]
    explicit = os.environ.get(env_key, "").strip()
    if explicit:
        candidate = Path(explicit)
        if not candidate.is_file():
            raise RuntimeError(f"{env_key} points to missing executable: {candidate}")
        return candidate.resolve(), f"env:{env_key}"

    # 1. Native PATH lookup (refuses .cmd/.bat/.ps1 launchers on Windows)
    found = HOST_PLATFORM.resolve_cli_program(TRANSPORTS[transport], os.environ)
    if found:
        return Path(found).resolve(), "PATH"

    # 2. Well-known Windows native installation paths
    if os.name == "nt":
        if transport == "antigravity_cli":
            local_app = os.environ.get("LOCALAPPDATA", "")
            if local_app:
                agy = Path(local_app) / "agy" / "bin" / "agy.exe"
                if agy.is_file():
                    return agy.resolve(), "localappdata"
        else:
            appdata = os.environ.get("APPDATA", "")
            npm_candidates = []
            if appdata:
                npm_root = Path(appdata) / "npm" / "node_modules"
                if transport == "claude_cli":
                    npm_candidates.append(npm_root / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
                elif transport == "codex_cli":
                    npm_candidates.extend([
                        npm_root / "@openai" / "codex" / "node_modules" / "@openai" / "codex-win32-x64" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe",
                        npm_root / "@openai" / "codex" / "node_modules" / "@openai" / "codex-win32-arm64" / "vendor" / "aarch64-pc-windows-msvc" / "bin" / "codex.exe",
                    ])
            for candidate in npm_candidates:
                if candidate.is_file():
                    return candidate.resolve(), "npm_global"

    # 3. Optional local repo config if present
    local_cfg = REPO_ROOT / ".runtime" / "config.json"
    if local_cfg.is_file():
        try:
            doc = json.loads(local_cfg.read_text(encoding="utf-8"))
            configured = (doc.get("provider_cli_paths") or {}).get(transport)
            if configured and Path(configured).is_file():
                return Path(configured).resolve(), "repo_config"
        except (OSError, ValueError):
            pass

    return None, "not_found"


def _selected_providers() -> set[str]:
    raw = os.environ.get("AGENT_RUNTIME_REAL_PROVIDERS", "").strip()
    if not raw:
        return set(ALL_PROVIDERS)
    chosen = {item.strip() for item in raw.split(",") if item.strip()}
    unknown = chosen - set(ALL_PROVIDERS)
    if unknown:
        raise ValueError(f"Unknown AGENT_RUNTIME_REAL_PROVIDERS entries: {sorted(unknown)}")
    return chosen


def _explicitly_targeted_real(config: pytest.Config) -> bool:
    """True when user invoked pytest targeting tests/real or set AGENT_RUNTIME_REAL_RUN=1."""
    if os.environ.get("AGENT_RUNTIME_REAL_RUN") == "1":
        return True
    for arg in config.args:
        normalized = str(arg).replace("\\", "/")
        if normalized == "tests/real" or normalized.startswith("tests/real/") or "/tests/real" in normalized:
            return True
    return False


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "real_smoke: fast core real-CLI acceptance scenarios (~2-3 min)")
    config.addinivalue_line("markers", "real_full: full real-CLI acceptance scenarios (timeouts, PG, security)")
    config._real_results = []  # type: ignore[attr-defined]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    tier = os.environ.get("AGENT_RUNTIME_REAL_TIER", "").strip().lower()
    if tier and tier not in {"smoke", "full"}:
        raise pytest.UsageError("AGENT_RUNTIME_REAL_TIER must be 'smoke' or 'full'")

    enabled = _explicitly_targeted_real(config)
    for item in items:
        if "tests/real" not in str(item.fspath).replace("\\", "/"):
            continue
        item.add_marker(pytest.mark.real_run)
        if not enabled:
            item.add_marker(pytest.mark.skip(reason="unverified: run `pytest tests/real` or set AGENT_RUNTIME_REAL_RUN=1"))
        elif tier == "smoke" and item.get_closest_marker("real_smoke") is None:
            item.add_marker(pytest.mark.skip(reason="unverified: skipped by AGENT_RUNTIME_REAL_TIER=smoke"))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]):
    outcome = yield
    report = outcome.get_result()
    if "tests/real" not in str(item.fspath).replace("\\", "/"):
        return
    entries = getattr(item.config, "_real_results", None)
    if entries is None:
        return
    if report.when == "call" or (report.when == "setup" and report.skipped) or (report.when in {"setup", "teardown"} and report.failed):
        status = "PASSED" if report.passed else "UNVERIFIED" if report.skipped else "FAILED"
        reason = ""
        if report.skipped and isinstance(report.longrepr, tuple) and len(report.longrepr) >= 3:
            reason = str(report.longrepr[2])
        elif report.failed:
            reason = str(report.longreprtext).splitlines()[-1] if report.longreprtext else "failed"
        entries[:] = [entry for entry in entries if entry["nodeid"] != item.nodeid]
        entries.append({
            "nodeid": item.nodeid,
            "phase": report.when,
            "status": status,
            "duration_s": round(getattr(report, "duration", 0.0), 2),
            "detail": reason,
        })


def pytest_terminal_summary(terminalreporter: Any, exitstatus: int, config: pytest.Config) -> None:
    entries = getattr(config, "_real_results", [])
    if not entries:
        return
    terminalreporter.write_sep("=", "REAL CLI VERIFICATION SUMMARY (UNVERIFIED != PASSED)")
    passed = sum(1 for e in entries if e["status"] == "PASSED")
    failed = sum(1 for e in entries if e["status"] == "FAILED")
    unverified = sum(1 for e in entries if e["status"] == "UNVERIFIED")
    terminalreporter.write_line(f"Total: {len(entries)} | PASSED: {passed} | FAILED: {failed} | UNVERIFIED: {unverified}")
    for entry in entries:
        line = f"  [{entry['status']:10s}] ({entry['duration_s']:5.1f}s) {entry['nodeid']}"
        if entry["detail"]:
            line += f" -- {entry['detail']}"
        terminalreporter.write_line(line)

    evidence_dir = os.environ.get("AGENT_RUNTIME_REAL_EVIDENCE_DIR", "").strip()
    if evidence_dir:
        out = Path(evidence_dir)
        out.mkdir(parents=True, exist_ok=True)
        (out / "real_summary.json").write_text(
            json.dumps(
                {
                    "counts": {"total": len(entries), "passed": passed, "failed": failed, "unverified": unverified},
                    "results": entries,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )


@pytest.fixture(scope="session")
def discovered_providers() -> dict[str, RealProviderConfig]:
    selected = _selected_providers()
    resolved: dict[str, RealProviderConfig] = {}
    for transport in ALL_PROVIDERS:
        if transport not in selected:
            continue
        program, source = _discover_native_program(transport)
        if program is None:
            continue
        model = os.environ.get(_MODEL_ENV[transport], "").strip() or _DEFAULT_MODELS[transport]
        effort = (
            os.environ.get(_EFFORT_ENV[transport], "").strip()
            or os.environ.get("AGENT_RUNTIME_REAL_EFFORT", "").strip()
            or _DEFAULT_EFFORTS[transport]
        )
        resolved[transport] = RealProviderConfig(
            transport=transport,
            program=program,
            model=model,
            effort=effort,
            source=source,
        )
    return resolved


@pytest.fixture
def provider_config(discovered_providers: dict[str, RealProviderConfig]):
    """Helper fixture: resolve one RealProviderConfig or honestly skip as UNVERIFIED."""
    def _get(transport: str) -> RealProviderConfig:
        if transport not in _selected_providers():
            pytest.skip(f"unverified: {transport} excluded by AGENT_RUNTIME_REAL_PROVIDERS")
        cfg = discovered_providers.get(transport)
        if cfg is None:
            pytest.skip(f"unverified: native {transport} executable not installed (set {_BIN_ENV[transport]})")
        return cfg
    return _get


@pytest.fixture
def any_primary_provider(discovered_providers: dict[str, RealProviderConfig]) -> RealProviderConfig:
    """Pick one available real CLI (preferring Claude, then Codex, then Antigravity)."""
    for transport in ("claude_cli", "codex_cli", "antigravity_cli"):
        if transport in discovered_providers:
            return discovered_providers[transport]
    pytest.skip("unverified: no real native CLI executable found on this host")


@pytest.fixture
def evidence_recorder(request: pytest.FixtureRequest):
    """Optionally save real run records under AGENT_RUNTIME_REAL_EVIDENCE_DIR for audit."""
    base = os.environ.get("AGENT_RUNTIME_REAL_EVIDENCE_DIR", "").strip()

    def _save(label: str, record: dict[str, Any]) -> None:
        if not base:
            return
        safe_node = request.node.name.replace("[", "_").replace("]", "").replace("/", "_").replace(":", "_")
        folder = Path(base) / safe_node
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{label}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")

    return _save


@pytest.fixture
def isolated_pg_url() -> str:
    url = os.environ.get("AGENT_RUNTIME_TEST_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("unverified: AGENT_RUNTIME_TEST_DATABASE_URL not set for real PostgreSQL archive test")
    return url
