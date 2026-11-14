"""Select the operating-system implementation of Runtime host operations.

Every operating-system difference used by Invocation sits behind
``HostPlatform``. One POSIX implementation and one Windows implementation live
in their own modules; this module chooses one of them once, from
``sys.platform``, at import. Callers use ``HOST_PLATFORM`` and contain no
platform branches. A host whose implementation cannot be imported gets
``UnsupportedHostPlatform``, which refuses every operation instead of
degrading silently.
"""

from __future__ import annotations

import importlib
from contextlib import contextmanager
from pathlib import Path
import sys
from typing import Any, Mapping, Protocol


class HostPlatform(Protocol):
    """Operating-system operations that Invocation needs from its host."""

    def acquire_lease_lock(self, handle: Any) -> None:
        """Take a non-blocking exclusive lock on the open lease file.

        Contention raises ``OSError`` with ``EACCES`` or ``EAGAIN``. The
        operating system releases the lock when the holding process exits.
        """

    def release_lease_lock(self, handle: Any) -> None:
        """Release the lock taken by ``acquire_lease_lock`` on the same handle."""

    def create_private_directory(self, *, prefix: str, short_path: bool = False,
                                 parent: Path | None = None) -> Path:
        """Allocate verified private state before its caller writes material."""

    def protected_read_roots(self) -> tuple[Path, ...]:
        """Host roots excluded by supported permission descriptions."""

    def credential_locations(self) -> tuple[Path, ...]:
        """Known provider and OS credential locations; no content inspection."""

    def provider_environment(self, source: Mapping[str, str], allowed_keys) -> dict[str, str]:
        """Filter existing allowed keys and host startup variables."""

    def private_directory_identity(self, directory: Path) -> Any:
        """Identity of a newly allocated private directory, compared again before disposal."""

    def remove_private_directory(self, directory: Path, identity: Any) -> None:
        """Dispose the private directory allocated at ``directory`` with ``identity``.

        The guarantee is host-specific, not a cross-platform promise. Windows
        binds disposal to the allocated directory object through held handles:
        a normal return means this call removed it, and a missing, replaced or
        unsafe allocation, or any disposal it cannot confirm, raises ``OSError``
        and leaves what remains. POSIX keeps its existing standard-library
        cleanup, in which an absent path is left alone and a replaced or
        symlinked path raises ``OSError`` and is retained.
        """

    def mount_codex_credential(self, source: Path, target: Path) -> None:
        """Mount this host's selected opaque authentication source."""

    def remove_codex_state(self, source: Path, state: Path, identity: Any, *,
                           mounted: bool, process_stopped: bool) -> None:
        """Dispose this invocation's credential reference or copy, then its owned state.

        Disposal is bound to the directory that still has ``identity`` at its
        allocated path; returning normally means this call removed it. An absent
        path proves neither removal nor process stop, because the state may have
        moved with its contents. An absent or replaced state, or any ownership,
        process-stop or safe-disposal condition the host cannot confirm, raises
        ``OSError`` and leaves whatever remains in place.
        """

    def create_cli_process(self, argv: list[str], *, cwd: Path, environment: Mapping[str, str]) -> Any:
        """Start one owned CLI process tree with binary stdin, stdout and stderr pipes.

        The result exposes pid, returncode, stdin, stdout, stderr, poll() and
        wait(timeout). POSIX starts a new session; Windows creates the process
        suspended inside a new Job and resumes it only after ownership is in place.
        A failure raises ``OSError``. If a child already existed, the host stopped
        its tree first and the error has ``process_created`` true and
        ``cleanup_error`` set unless that stop was confirmed.
        """

    def observe_cli_process(self, process: Any) -> None:
        """Refresh ownership evidence while the root runs; raises if it is unavailable."""

    def stop_cli_process(self, process: Any) -> None:
        """Stop every owned process and confirm closure within a bound, or raise."""

    def release_cli_process(self, process: Any) -> None:
        """Release native resources after stopping; never evidence of a stopped tree."""


class UnsupportedHostError(RuntimeError):
    """Raised when this host has no correct implementation of an operation."""


_UNSUPPORTED_LEASE_MESSAGE = (
    "Attempt workspace leasing requires a POSIX host (fcntl) or a "
    "Windows host (msvcrt); duplicate-dispatch fencing is unsupported "
    "on this platform"
)


class UnsupportedHostPlatform:
    """Host with no supported implementation: every operation fails closed."""

    def acquire_lease_lock(self, handle: Any) -> None:
        raise UnsupportedHostError(_UNSUPPORTED_LEASE_MESSAGE)

    def release_lease_lock(self, handle: Any) -> None:
        raise UnsupportedHostError(_UNSUPPORTED_LEASE_MESSAGE)

    def create_private_directory(self, **kwargs):
        raise UnsupportedHostError("Private directories are unsupported on this host")

    def protected_read_roots(self):
        raise UnsupportedHostError("Protected locations are unsupported on this host")

    def credential_locations(self):
        raise UnsupportedHostError("Credential locations are unsupported on this host")

    def provider_environment(self, *args, **kwargs):
        raise UnsupportedHostError("Provider environment is unsupported on this host")

    def private_directory_identity(self, *args, **kwargs):
        raise UnsupportedHostError("Private directory identity is unsupported on this host")

    def remove_private_directory(self, *args, **kwargs):
        raise UnsupportedHostError("Private directory disposal is unsupported on this host")

    def mount_codex_credential(self, *args, **kwargs):
        raise UnsupportedHostError("Codex credential mounting is unsupported on this host")

    def remove_codex_state(self, *args, **kwargs):
        raise UnsupportedHostError("Codex credential disposal is unsupported on this host")

    def create_cli_process(self, *args, **kwargs):
        raise UnsupportedHostError("Owned CLI processes are unsupported on this host")

    def observe_cli_process(self, *args, **kwargs):
        raise UnsupportedHostError("Owned CLI processes are unsupported on this host")

    def stop_cli_process(self, *args, **kwargs):
        raise UnsupportedHostError("Owned CLI processes are unsupported on this host")

    def release_cli_process(self, *args, **kwargs):
        raise UnsupportedHostError("Owned CLI processes are unsupported on this host")


_WINDOWS_PLATFORM = "win32"
_WINDOWS_MODULE = "agent_runtime.invocation.invocation_windows_host_operation"
_POSIX_MODULE = "agent_runtime.invocation.invocation_posix_host_operation"
_IMPLEMENTATION_CLASS = "HOST_PLATFORM_IMPLEMENTATION"


def select_host_platform(platform: str) -> HostPlatform:
    """Return the implementation for ``platform`` (a ``sys.platform`` value).

    ``"win32"`` selects the Windows module and every other value the POSIX
    module. If the selected module cannot be imported on this host, the
    result is ``UnsupportedHostPlatform``.
    """

    module_name = _WINDOWS_MODULE if platform == _WINDOWS_PLATFORM else _POSIX_MODULE
    try:
        module = importlib.import_module(module_name)
    except ImportError:
        return UnsupportedHostPlatform()
    return getattr(module, _IMPLEMENTATION_CLASS)()


HOST_PLATFORM: HostPlatform = select_host_platform(sys.platform)


@contextmanager
def private_temporary_directory(*, prefix: str, short_path: bool = False, parent: Path | None = None):
    """Allocate through the host, yield it, then have the host dispose that same allocation.

    The host captures the allocation identity before the caller receives the
    directory. If it cannot, nothing is yielded, no recursive cleanup is tried
    and the allocation is retained behind an ``OSError`` that names it.
    Disposal is ``HOST_PLATFORM.remove_private_directory`` with that identity;
    this shared code neither interprets identities nor deletes by path, and the
    cleanup guarantee is the selected host's. A disposal ``OSError`` keeps an
    in-flight caller exception in its displayed chain.
    """
    directory = HOST_PLATFORM.create_private_directory(prefix=prefix, short_path=short_path, parent=parent)
    try:
        identity = HOST_PLATFORM.private_directory_identity(directory)
    except OSError as failure:
        raise OSError(f"Runtime private directory identity could not be captured; "
                      f"the allocation at {directory} was retained") from failure
    try:
        yield directory
    finally:
        HOST_PLATFORM.remove_private_directory(directory, identity)


__all__: list[str] = []
