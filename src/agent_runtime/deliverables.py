"""Explicit, bounded end-of-run file copies. Source projects are never written or cleaned."""
from contextlib import ExitStack, contextmanager
import hashlib
import math
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile

from .definitions import json_bytes, ordinary_path
from .invocation.invocation_workspace_preparation import utc_now_instant


def normalize_context(values):
    """Validate and copy a flat caller-declared non-secret ``context_refs`` mapping.

    Accepts at most 32 short-keyed entries with finite JSON scalar values
    (strings up to 1024 UTF-8 bytes without NUL), totaling at most 16 KiB JSON.
    Refuses common literal credential key names.
    """
    if values is None:
        return {}
    if not isinstance(values, dict) or len(values) > 32:
        raise ValueError("context_refs must be a map with at most 32 nonsecret entries")
    result = dict(values)
    for key, value in result.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key):
            raise ValueError("context keys must be short names")
        if key.lower() in {"password", "token", "secret", "dsn", "api_key", "authorization", "cookie"}:
            raise ValueError("credential fields are not execution context")
        if value is not None and type(value) not in (str, bool, int, float):
            raise ValueError("context values must be JSON scalars")
        if isinstance(value, str) and ("\0" in value or len(value.encode("utf-8")) > 1024):
            raise ValueError("context text is invalid or too long")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("context numbers must be finite")
    if len(json_bytes(result)) > 16384:
        raise ValueError("context_refs exceeds 16 KiB")
    return result


def normalize_deliverables(names):
    """Validate and normalize up to 64 portable project-relative deliverable paths.

    Converts backslashes to ``/``, rejects drives, traversal, reserved Windows
    device names, trailing dots/spaces, duplicate/overlapping paths, and
    inconsistent casing across shared parent directories.
    """
    if not isinstance(names, (list, tuple)) or len(names) > 64:
        raise ValueError("deliverables must list at most 64 relative files")
    normalized, seen, directories = [], set(), {}
    for name in names:
        name = os.fspath(name).replace("\\", "/")
        parts = name.split("/")
        if PureWindowsPath(name).drive or len(parts) > 30:
            raise ValueError("deliverable must be a relative file with at most 30 path components")
        for part in parts:
            if (not part or part in {".", ".."} or part.endswith((".", " "))
                    or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
                    or part.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10))}):
                raise ValueError("deliverable path is not a portable relative filename")
        for depth in range(1, len(parts)):
            prefix = "/".join(parts[:depth])
            if directories.setdefault(prefix.casefold(), prefix) != prefix:
                raise ValueError("deliverable parent directories use inconsistent casing")
        key = name.casefold()
        if any(key == other or key.startswith(other + "/") or other.startswith(key + "/") for other in seen):
            raise ValueError("duplicate, case-colliding or overlapping deliverable paths")
        seen.add(key)
        normalized.append(name)
    return tuple(normalized)


@contextmanager
def _source_file(root, parts):
    if os.name == "nt":
        from .invocation.invocation_windows_directory_preparation import held_read_file
        with held_read_file(root, parts) as stream:
            yield stream
    else:
        with ExitStack() as held:
            parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            held.callback(os.close, parent)
            for part in parts[:-1]:
                parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                held.callback(os.close, parent)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                yield stream


class DeliverableSizeLimitError(ValueError):
    """Raised when a declared deliverable exceeds its per-file or total copy byte budget."""


def capture_deliverables(project, attempt, names, *, max_file_bytes, max_total_bytes, skip_reason=None, cancel_requested=None):
    """Copy declared project files read-only into ``attempt/deliverables/`` after stop.

    Each file is opened via handle-anchored traversal (refusing symlinks and
    junctions), streamed in bounded chunks under ``max_file_bytes`` and
    ``max_total_bytes`` (clamped at zero), verified for stat stability before
    atomic rename into the Attempt, and reported independently. Capture
    failures never overwrite the model output.
    """
    rows = [{"declared_path": name, "snapshot_path": None, "capture_timing": "end_of_run",
             "captured_at_utc": None, "status": "not_captured", "size_bytes": None, "sha256": None,
             "error": skip_reason} for name in names]
    if not names or skip_reason:
        return rows
    folder = attempt / "deliverables"
    try:
        folder.mkdir()  # A provider-created tree is not a snapshot destination.
    except OSError as exc:
        for row in rows:
            row.update(status="capture_failed", error={"error_type": type(exc).__name__, "message": str(exc)})
        return rows
    remaining = max_total_bytes
    for row in rows:
        temporary = None
        try:
            if cancel_requested and cancel_requested():
                raise KeyboardInterrupt()
            parts = row["declared_path"].split("/")
            target = folder.joinpath(*parts)
            with _source_file(project, parts) as source:
                before = os.fstat(source.fileno())
                if not stat.S_ISREG(before.st_mode):
                    raise ValueError("deliverable is not a regular file")
                if before.st_size > min(max_file_bytes, remaining):
                    raise DeliverableSizeLimitError("deliverable exceeds the per-file or remaining total byte budget")
                target.parent.mkdir(parents=True, exist_ok=True)
                ordinary_path(target.parent, root=folder)
                fd, temporary = tempfile.mkstemp(prefix=".capture-", dir=target.parent)
                digest, size = hashlib.sha256(), 0
                with os.fdopen(fd, "wb") as output:
                    while True:
                        if cancel_requested and cancel_requested():
                            raise KeyboardInterrupt()
                        block = source.read(min(1 << 20, max_file_bytes - size + 1, remaining + 1))
                        if not block:
                            break
                        size += len(block)
                        over_total = len(block) > remaining
                        remaining = max(0, remaining - len(block))
                        if size > max_file_bytes or over_total:
                            raise DeliverableSizeLimitError("deliverable grew beyond its byte budget")
                        output.write(block)
                        digest.update(block)
                    output.flush()
                    os.fsync(output.fileno())
                after = os.fstat(source.fileno())
                if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino) or size != after.st_size:
                    raise OSError("deliverable changed while being read")
                os.rename(temporary, target)
            row.update(snapshot_path=target.relative_to(attempt).as_posix(), status="captured",
                       captured_at_utc=utc_now_instant(), size_bytes=size, sha256=digest.hexdigest(), error=None)
        except KeyboardInterrupt:
            row.update(status="cancelled", error={"error_type": "KeyboardInterrupt", "message": "capture cancelled"})
            for pending in rows:
                if pending["status"] == "not_captured":
                    pending["error"] = {"error_type": "CaptureCancelled", "message": "capture cancelled"}
            break
        except Exception as exc:
            row.update(status="too_large" if isinstance(exc, DeliverableSizeLimitError) else "missing" if isinstance(exc, FileNotFoundError) else "capture_failed",
                       error={"error_type": type(exc).__name__, "message": str(exc)})
        finally:
            if temporary:
                try:
                    Path(temporary).unlink(missing_ok=True)
                except OSError:
                    pass  # Keep the original capture failure; incomplete scenes are not auto-cleaned.
    return rows


def verify_deliverables(record, files):
    """Check declared captured bytes against the archive's already-computed file index."""
    indexed = {(item["attempt_id"], item["relative_path"]): item for item in files}
    for row in record.get("deliverables") or []:
        if row["status"] != "captured":
            continue
        expected = "deliverables/" + normalize_deliverables([row["declared_path"]])[0]
        entry = indexed.get((record.get("attempt_id"), expected))
        if (row["snapshot_path"] != expected or entry is None
                or (entry["size_bytes"], entry["sha256"]) != (row["size_bytes"], row["sha256"])):
            raise ValueError("declared deliverable snapshot is missing or changed")
