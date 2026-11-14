"""Windows implementation of Runtime host operations.

This module uses the standard library and its native directory, credential and
process helpers; it is selected by ``invocation_host_platform_selection`` and must
not import it back.
"""

from __future__ import annotations

import msvcrt
import os
from pathlib import Path
import tempfile
from typing import Any

from .invocation_windows_directory_preparation import (
    create_private_directory, directory_identity, held_private_directory, remove_held_directory,
)
from .invocation_windows_credential_preparation import copy_authentication, remove_authentication
from .invocation_windows_process_operation import create_job_process


# Windows locks are mandatory byte-range locks on explicit offsets, not on the
# whole file. The lease locks one byte far past the PID record that the lease
# writes at offset 0, so the record stays readable and rewritable by other
# handles while the lock is held, and the file is not extended. Every process
# contends on this same byte. Public so tests can hold the same region.
WINDOWS_LEASE_LOCK_OFFSET = 1 << 30


class WindowsHostPlatform:
    """Host operations backed by the Windows C runtime."""

    def acquire_lease_lock(self, handle: Any) -> None:
        """Take a non-blocking ``LockFileEx`` lock on the lease byte.

        ``msvcrt.locking`` acts at the current file position, so the position
        is set to the lease byte first. The lock conflicts with every other
        handle, including a second open of the same file in this process.
        Windows releases it after the owning process terminates, but
        asynchronously: for a short time after a crash a new lease can still
        see contention. Contention raises ``OSError`` with ``EACCES``.
        """

        os.lseek(handle.fileno(), WINDOWS_LEASE_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def release_lease_lock(self, handle: Any) -> None:
        """Unlock the lease byte; writing the PID moved the file position."""

        os.lseek(handle.fileno(), WINDOWS_LEASE_LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def create_private_directory(self, *, prefix, short_path=False, parent=None):
        return create_private_directory(prefix=prefix, parent=parent)

    def protected_read_roots(self):
        profile = Path.home().resolve()
        container = profile.parent if profile.parent != Path(profile.anchor) else profile
        roots = [container, Path(tempfile.gettempdir()).resolve()]
        if os.environ.get("SystemRoot"):
            roots.append(Path(os.environ["SystemRoot"]) / "Temp")
        return tuple(dict.fromkeys(roots))

    def credential_locations(self):
        home = Path.home().resolve()
        roots = [home / ".codex", home / ".claude", home / ".claude.json"]
        for name in ("LOCALAPPDATA", "APPDATA"):
            if os.environ.get(name):
                base = Path(os.environ[name]) / "Microsoft"
                roots.extend(base / child for child in ("Credentials", "Vault", "Protect"))
        return tuple(dict.fromkeys(path.resolve() for path in roots))

    def provider_environment(self, source, allowed_keys):
        allowed = {key.upper() for key in allowed_keys} | {
            "SYSTEMROOT", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
            "COMSPEC", "PATHEXT", "SYSTEMDRIVE",
        }
        return {key: value for key, value in source.items() if key.upper() in allowed}

    def private_directory_identity(self, directory):
        return directory_identity(directory)

    def remove_private_directory(self, directory, identity):
        """Dispose the allocation through one held, identity-verified root handle.

        The root is opened at its allocated path without following a final reparse
        point and must still be the ordinary directory with its allocation-time
        volume/file identity. Descendants are enumerated, opened, re-verified and
        deleted only relative to held directory handles, so a later path replacement
        or reparse point cannot redirect disposal. A normal return means this call
        removed the allocation. A missing or replaced root, a reparse, multiply linked
        or read-only entry, a concurrent change, or any failed open, query, delete or
        close raises OSError naming the allocated location and leaves what remains;
        entries already removed are not restored. Moved directories are not searched
        for and access control is never changed to force removal.
        """
        try:
            with held_private_directory(directory, identity) as root:
                remove_held_directory(root, identity)
        except OSError as failure:
            # The cause keeps any in-flight caller exception in its own displayed context.
            raise OSError(f"Runtime private directory at {directory} could not be confirmed disposed; "
                          f"its remaining state was retained: {failure}") from failure

    def mount_codex_credential(self, source, target):
        copy_authentication(source, target)

    def remove_codex_state(self, source, state, identity, *, mounted, process_stopped):
        """Dispose the copy and owned state through one held, identity-verified root handle.

        Success means this call deleted them through that handle. An absent or replaced
        root, or unconfirmed process stop, raises OSError. An unmounted partial copy is
        owned private state and follows the same rules.
        """
        with held_private_directory(state, identity) as root:
            remove_authentication(root, process_stopped=process_stopped)
            remove_held_directory(root, identity)

    def create_cli_process(self, argv, *, cwd, environment):
        """Create the native .exe suspended inside a new Runtime-owned Job, then resume it.

        Bare names resolve only through the supplied PATH and script launchers are
        refused. No child instruction runs unless Job membership, inherited handles
        and the parent streams were established; there is no uncontained fallback.
        """
        return create_job_process(argv, cwd=cwd, environment=environment)

    def observe_cli_process(self, process):
        """Creation-time Job membership already owns every descendant; nothing to sample."""

    def stop_cli_process(self, process):
        """Terminate remaining Job members, then require the root exit and an empty Job."""
        process.stop_tree()

    def release_cli_process(self, process):
        """Close the process and Job handles after the tree was stopped."""
        process.release()


HOST_PLATFORM_IMPLEMENTATION = WindowsHostPlatform


__all__: list[str] = []
