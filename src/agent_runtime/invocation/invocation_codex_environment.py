"""Prepare host-selected private authentication state without interpreting its contents."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Mapping

from .invocation_host_platform_selection import HOST_PLATFORM


_ENVIRONMENT_KEYS = frozenset({
    "HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "CODEX_CA_CERTIFICATE",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
})


class CodexEnvironmentCleanupError(RuntimeError):
    """Private state was retained; its locator belongs in private diagnostics."""

    def __init__(self, state: Path) -> None:
        self.recovery_path = state
        super().__init__(f"Codex private state retained at {state}; inspect it before authentication reuse")


class _CodexEnvironment(dict):
    """Child environment values with private lifecycle metadata outside the mapping."""

    def __init__(self, values, source):
        super().__init__(values)
        self._credential_source = source
        self.process_stop_confirmed = True

    @property
    def credential_source(self):
        return self._credential_source


@contextmanager
def prepare_codex_environment(
    *, workspace_root: Path, auth_file: Path | None = None,
    source_environment: Mapping[str, str],
) -> Iterator[dict[str, str]]:
    """Yield a fresh child environment backed by one file authentication source.

    An explicit auth_file wins; otherwise resolve CODEX_HOME/auth.json, or the
    user's standard .codex/auth.json when CODEX_HOME is unset. No alternate
    source, keychain, login or token parsing is attempted. State must be outside
    the caller-owned workspace cleanup tree before mounting authentication.

    HostPlatform owns POSIX reference retention and Windows private-copy disposal,
    bound to the state directory identity taken at allocation. State that is no
    longer at its allocated path is reported as a cleanup failure, never assumed
    removed. The trusted Adapter updates process_stop_confirmed from actual
    invocation evidence; the metadata never becomes a child environment variable.
    This context stays inside Adapter cleanup and outside workspace cleanup.
    Retention is local temporary recovery, not a durable credential backup.
    """
    if auth_file is None:
        provider_root = source_environment.get("CODEX_HOME")
        if provider_root is not None:
            if not provider_root.strip():
                raise ValueError("CODEX_HOME must name the selected credential directory")
            auth_file = Path(provider_root) / "auth.json"
        else:
            home = source_environment.get("HOME")
            auth_file = (Path(home) if home else Path.home()) / ".codex" / "auth.json"
    source = Path(auth_file).expanduser().absolute()
    if source.is_symlink() or not source.is_file():
        raise FileNotFoundError("Codex file credential source is unavailable; provide one regular auth_file")

    state = HOST_PLATFORM.create_private_directory(prefix="agent-runtime-codex-state-")
    if state.is_relative_to(Path(workspace_root).resolve()):
        state.rmdir()  # No credential reference has been installed yet.
        raise ValueError("Codex private state must be outside the workspace cleanup tree")
    reference = state / "auth.json"
    try:
        identity = HOST_PLATFORM.private_directory_identity(state)
    except BaseException:
        state.rmdir()  # Still empty: no credential has been mounted.
        raise
    environment = _CodexEnvironment(HOST_PLATFORM.provider_environment(source_environment, _ENVIRONMENT_KEYS), source)
    mounted = False
    try:
        HOST_PLATFORM.mount_codex_credential(source, reference)
        mounted = True
        environment["CODEX_HOME"] = str(state)
        yield environment
    finally:
        try:
            HOST_PLATFORM.remove_codex_state(source, state, identity, mounted=mounted,
                                             process_stopped=environment.process_stop_confirmed)
        except OSError as exc:
            raise CodexEnvironmentCleanupError(state) from exc


__all__: list[str] = []
