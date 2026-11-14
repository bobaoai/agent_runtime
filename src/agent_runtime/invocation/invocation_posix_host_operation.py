"""POSIX implementation of Runtime host operations (macOS and Linux).

This module imports only the standard library; it is selected by
``invocation_host_platform_selection`` and must not import it back.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any


class PosixHostPlatform:
    """Host operations backed by POSIX system calls."""

    def acquire_lease_lock(self, handle: Any) -> None:
        """Take a non-blocking ``flock`` on the whole lease file.

        The kernel releases the lock when the holding process exits, including
        after a crash. Contention raises ``OSError`` with ``EAGAIN``.
        """

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def release_lease_lock(self, handle: Any) -> None:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def create_private_directory(self, *, prefix, short_path=False, parent=None):
        directory = parent if parent is not None else ("/tmp" if short_path else None)
        return Path(tempfile.mkdtemp(prefix=prefix, dir=directory)).resolve()

    def protected_read_roots(self):
        return tuple(Path(value) for value in (
            "/Users", "/Volumes", "/tmp", "/private/tmp", "/private/var/folders", "/var/folders"))

    def credential_locations(self):
        home = Path.home()
        return tuple(path.resolve() for path in (
            home / ".codex", home / ".claude", home / ".claude.json", home / "Library/Keychains"))

    def provider_environment(self, source, allowed_keys):
        return {key: value for key, value in source.items() if key in allowed_keys}

    def private_directory_identity(self, directory):
        current = directory.stat()
        return current.st_dev, current.st_ino

    def remove_private_directory(self, directory, identity):
        """Keep the accepted POSIX cleanup of a common private directory.

        An absent path is left alone. A symlink, or a directory whose device and
        inode differ from ``identity``, raises OSError and is retained. Otherwise
        ``shutil.rmtree`` removes the tree; no new race-resistance claim is made.
        """
        if not os.path.lexists(directory):
            return
        current = directory.lstat()
        if directory.is_symlink() or (current.st_dev, current.st_ino) != identity:
            raise OSError("Runtime private directory was replaced; cleanup retained it")
        shutil.rmtree(directory)

    def mount_codex_credential(self, source, target):
        target.symlink_to(source)

    def remove_codex_state(self, source, state, identity, *, mounted, process_stopped):
        """Keep the existing reference contract; a replaced reference or state is retained.

        As before batch 3, an absent state path is a cleanup failure, not a removal.
        """
        if not os.path.lexists(state):
            raise OSError("Codex private state is no longer at its allocated path; its disposal cannot be confirmed")
        current = state.lstat()
        if state.is_symlink() or (current.st_dev, current.st_ino) != identity:
            raise OSError("Codex private state was replaced; private state retained")
        if mounted:
            target = state / "auth.json"
            if target.is_symlink() and target.readlink() == source:
                target.unlink()
            elif os.path.lexists(target):
                raise OSError("Codex authentication reference was replaced; private state retained")
        shutil.rmtree(state)


HOST_PLATFORM_IMPLEMENTATION = PosixHostPlatform


__all__: list[str] = []
