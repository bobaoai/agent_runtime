"""POSIX implementation of Runtime host operations (macOS and Linux).

This module imports the standard library and psutil; it is selected by
``invocation_host_platform_selection`` and must not import it back.
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
from typing import Any

import psutil


def _remember_descendants(process):
    """Retain psutil identities while ancestry establishes invocation ownership.

    No command lines or environments are read. A vanished intermediate parent
    can hide never-observed descendants; this is not an OS daemon container.
    """
    owned = getattr(process, "_runtime_descendants", None)
    if owned is None:
        owned = process._runtime_descendants = set()
    parent = getattr(process, "_runtime_process_identity", None)
    if parent is None and process.poll() is None:
        try:
            parent = psutil.Process(process.pid)
            parent.create_time()
            process._runtime_process_identity = parent
        except psutil.NoSuchProcess:
            parent = None
    roots = ([parent] if parent is not None else []) + list(owned)
    for root in roots:
        try:
            for child in root.children(recursive=True):
                child.create_time()  # Identity must be observable before retention.
                owned.add(child)
        except psutil.NoSuchProcess:
            continue


def _stop_process_group(process: subprocess.Popen) -> None:
    errors = []
    try:
        _remember_descendants(process)
    except Exception as exc:
        errors.append("descendant ownership could not be confirmed: " + str(exc))
    owned = list(getattr(process, "_runtime_descendants", ()))
    for child in owned:
        try:
            if not child.is_running():
                continue
            child.kill()  # psutil checks PID reuse before signaling.
        except (psutil.NoSuchProcess, ProcessLookupError):
            pass
        except (psutil.Error, OSError) as exc:
            errors.append("owned descendant could not be stopped: " + str(exc))
    # Popen created this session/group. Its leader may already have exited
    # before discovery; unobserved same-group children still belong to it.
    # Always terminate the known group, independently of ancestry sampling.
    try:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except PermissionError:
            # Darwin may report EPERM for an exited, unreaped group leader.
            # Reap only if already finished and retry the same known group;
            # a live leader or a second denial remains a cleanup failure.
            if process.poll() is None:
                raise
            os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as exc:
        errors.append("Provider group could not be stopped: " + str(exc))
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired as exc:
        errors.append("CLI process did not stop after cleanup: " + str(exc))
    try:
        _, alive = psutil.wait_procs(owned, timeout=3)
        survivors = [child for child in alive
                     if child.is_running() and child.status() != psutil.STATUS_ZOMBIE]
        if survivors:
            errors.append("Runtime-owned background processes did not stop")
    except psutil.Error as exc:
        errors.append("descendant termination could not be confirmed: " + str(exc))
    if errors:
        raise RuntimeError("; ".join(errors))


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

    def create_cli_process(self, argv, *, cwd, environment):
        """Start argv in a new session whose group Runtime later terminates.

        Popen reaps a child whose exec failed before raising, so a raised OSError
        leaves no created process behind.
        """
        return subprocess.Popen(
            argv, cwd=cwd, env=environment, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )

    def observe_cli_process(self, process):
        """Sample and retain descendant identities while ancestry still shows them."""
        _remember_descendants(process)

    def stop_cli_process(self, process):
        """Stop retained descendants and the session group, then confirm their exit."""
        _stop_process_group(process)

    def release_cli_process(self, process):
        """Popen owns no further native resource once its streams are closed."""


HOST_PLATFORM_IMPLEMENTATION = PosixHostPlatform


__all__: list[str] = []
