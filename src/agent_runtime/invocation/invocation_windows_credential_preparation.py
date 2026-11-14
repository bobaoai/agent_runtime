"""Opaque Windows Codex credential copy and handle-bound disposal."""

from contextlib import ExitStack, contextmanager
import ctypes as c
from ctypes import wintypes as w
import hashlib
from pathlib import Path

from .invocation_windows_directory_preparation import (
    _kernel, _create, _close, _check, _function, _directory_handle,
)


_MAX_BYTES = 1024 * 1024


class _FileInfo(c.Structure):
    _fields_ = [
        ("attributes", w.DWORD), ("created", w.FILETIME), ("accessed", w.FILETIME),
        ("written", w.FILETIME), ("volume", w.DWORD), ("size_high", w.DWORD),
        ("size_low", w.DWORD), ("links", w.DWORD), ("index_high", w.DWORD),
        ("index_low", w.DWORD),
    ]


_file_info = _function(_kernel, "GetFileInformationByHandle", [w.HANDLE, c.POINTER(_FileInfo)], w.BOOL)
_file_type = _function(_kernel, "GetFileType", [w.HANDLE], w.DWORD)
_read = _function(_kernel, "ReadFile", [w.HANDLE, w.LPVOID, w.DWORD, c.POINTER(w.DWORD), w.LPVOID], w.BOOL)
_write = _function(_kernel, "WriteFile", [w.HANDLE, w.LPVOID, w.DWORD, c.POINTER(w.DWORD), w.LPVOID], w.BOOL)
_flush = _function(_kernel, "FlushFileBuffers", [w.HANDLE], w.BOOL)
_seek = _function(_kernel, "SetFilePointerEx", [w.HANDLE, c.c_longlong, w.LPVOID, w.DWORD], w.BOOL)
_dispose = _function(_kernel, "SetFileInformationByHandle", [w.HANDLE, c.c_int, w.LPVOID, w.DWORD], w.BOOL)


def _identity(value):
    return value.volume, value.index_high, value.index_low


def _size(value):
    return (value.size_high << 32) | value.size_low


def _signature(value):
    return _identity(value), _size(value), value.written.dwHighDateTime, value.written.dwLowDateTime


def _info(handle):
    value = _FileInfo()
    _check(_file_info(handle, c.byref(value)))
    if _file_type(handle) != 1 or value.attributes & (0x10 | 0x400):
        raise OSError("Codex authentication must be an ordinary disk file")
    return value


@contextmanager
def _file(path, *, create=False, delete=False):
    access = 0x10000 | 0x80 if delete else (0xC0000000 if create else 0x80000000)
    handle = _create(str(path), access, 1, None, 1 if create else 3, 0x02200080, None)
    if handle == c.c_void_p(-1).value:
        error = c.get_last_error()
        if delete and error in (2, 3):
            yield None
            return
        raise c.WinError(error)
    try:
        _info(handle)
        yield handle
    finally:
        _check(_close(handle))


def _hold_parents(stack, path):
    if not path.is_absolute() or ".." in path.parts:
        raise OSError("Codex authentication needs an absolute path without traversal")
    for parent in reversed(path.parents):
        stack.enter_context(_directory_handle(parent))


def _read_chunk(handle, maximum):
    buffer = c.create_string_buffer(maximum)
    count = w.DWORD()
    _check(_read(handle, buffer, maximum, c.byref(count), None))
    return buffer.raw[:count.value]


def _write_chunk(handle, body):
    buffer = c.create_string_buffer(body)
    offset = 0
    while offset < len(body):
        count = w.DWORD()
        _check(_write(handle, c.byref(buffer, offset), len(body) - offset, c.byref(count), None))
        if not 0 < count.value <= len(body) - offset:
            raise OSError("Codex authentication copy was incomplete")
        offset += count.value


def copy_authentication(source: Path, target: Path) -> None:
    """Copy one bounded ordinary file into an already protected private directory."""
    source, target = Path(source).absolute(), Path(target).absolute()
    with ExitStack() as stack:
        _hold_parents(stack, source)
        _hold_parents(stack, target)
        reader = stack.enter_context(_file(source))
        before = _info(reader)
        expected_size = _size(before)
        if expected_size > _MAX_BYTES:
            raise OSError("Codex authentication source exceeds its bounded copy size")
        writer = stack.enter_context(_file(target, create=True))
        created = _info(writer)
        digest = hashlib.sha256()
        count = 0
        while count < expected_size:
            chunk = _read_chunk(reader, min(65536, expected_size - count))
            if not chunk:
                raise OSError("Codex authentication source changed during copying")
            digest.update(chunk)
            _write_chunk(writer, chunk)
            count += len(chunk)
        _check(_flush(writer))
        after = _info(reader)
        written = _info(writer)
        if (_signature(before) != _signature(after) or _identity(created) != _identity(written)
                or _size(written) != expected_size):
            raise OSError("Codex authentication copy identity or size changed")
        _check(_seek(writer, 0, None, 0))
        readback = hashlib.sha256()
        count = 0
        while count < expected_size:
            chunk = _read_chunk(writer, min(65536, expected_size - count))
            if not chunk:
                raise OSError("Codex authentication copy readback was incomplete")
            readback.update(chunk)
            count += len(chunk)
        if readback.digest() != digest.digest() or _signature(written) != _signature(_info(writer)):
            raise OSError("Codex authentication copy readback differs")


def remove_authentication(target: Path, *, process_stopped: bool) -> None:
    """Remove the opened ordinary copy only after the caller confirms process stop."""
    if process_stopped is not True:
        raise OSError("Codex process stop is unconfirmed; private authentication retained")
    with _file(Path(target).absolute(), delete=True) as handle:
        if handle is None:
            return
        delete = w.BOOL(True)
        _check(_dispose(handle, 4, c.byref(delete), c.sizeof(delete)))


__all__: list[str] = []

