"""Native Windows directory access control for Runtime-owned private state."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import tempfile


class _AttributeTag(c.Structure):
    _fields_ = [("attributes", w.DWORD), ("tag", w.DWORD)]


class _AclHeader(c.Structure):
    _fields_ = [("revision", w.BYTE), ("padding", w.BYTE), ("size", w.WORD),
                ("count", w.WORD), ("padding2", w.WORD)]


class _AceHeader(c.Structure):
    _fields_ = [("kind", w.BYTE), ("flags", w.BYTE), ("size", w.WORD), ("mask", w.DWORD)]


_kernel = c.WinDLL("kernel32", use_last_error=True)
_security = c.WinDLL("advapi32", use_last_error=True)
_FULL_CONTROL = 0x1F01FF


def _function(library, name, args, result):
    function = getattr(library, name)
    function.argtypes, function.restype = args, result
    return function


_create = _function(_kernel, "CreateFileW",
    [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE], w.HANDLE)
_close = _function(_kernel, "CloseHandle", [w.HANDLE], w.BOOL)
_free = _function(_kernel, "LocalFree", [w.LPVOID], w.LPVOID)
_current = _function(_kernel, "GetCurrentProcess", [], w.HANDLE)
_info = _function(_kernel, "GetFileInformationByHandleEx",
    [w.HANDLE, c.c_int, w.LPVOID, w.DWORD], w.BOOL)
_token = _function(_security, "OpenProcessToken",
    [w.HANDLE, w.DWORD, c.POINTER(w.HANDLE)], w.BOOL)
_token_info = _function(_security, "GetTokenInformation",
    [w.HANDLE, c.c_int, w.LPVOID, w.DWORD, c.POINTER(w.DWORD)], w.BOOL)
_sid_text = _function(_security, "ConvertSidToStringSidW",
    [w.LPVOID, c.POINTER(w.LPWSTR)], w.BOOL)
_convert = _function(_security, "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    [w.LPCWSTR, w.DWORD, c.POINTER(w.LPVOID), c.POINTER(w.DWORD)], w.BOOL)
_dacl = _function(_security, "GetSecurityDescriptorDacl",
    [w.LPVOID, c.POINTER(w.BOOL), c.POINTER(w.LPVOID), c.POINTER(w.BOOL)], w.BOOL)
_set = _function(_security, "SetSecurityInfo",
    [w.HANDLE, c.c_int, w.DWORD, w.LPVOID, w.LPVOID, w.LPVOID, w.LPVOID], w.DWORD)
_get = _function(_security, "GetSecurityInfo",
    [w.HANDLE, c.c_int, w.DWORD, w.LPVOID, w.LPVOID, c.POINTER(w.LPVOID),
     w.LPVOID, c.POINTER(w.LPVOID)], w.DWORD)
_control = _function(_security, "GetSecurityDescriptorControl",
    [w.LPVOID, c.POINTER(w.WORD), c.POINTER(w.DWORD)], w.BOOL)
_ace = _function(_security, "GetAce", [w.LPVOID, w.DWORD, c.POINTER(w.LPVOID)], w.BOOL)


def _check(value):
    if not value:
        raise c.WinError(c.get_last_error())


def _check_status(value):
    if value:
        raise c.WinError(value)


def _sid_string(pointer):
    value = w.LPWSTR()
    _check(_sid_text(pointer, c.byref(value)))
    try:
        return value.value
    finally:
        _free(c.cast(value, w.LPVOID))


def current_user_sid() -> str:
    handle = w.HANDLE()
    _check(_token(_current(), 0x0008, c.byref(handle)))
    try:
        length = w.DWORD()
        _token_info(handle, 1, None, 0, c.byref(length))
        if not 0 < length.value <= 65536:
            raise OSError("Windows user identity is unavailable")
        buffer = c.create_string_buffer(length.value)
        _check(_token_info(handle, 1, buffer, length.value, c.byref(length)))
        return _sid_string(c.cast(buffer, c.POINTER(w.LPVOID)).contents)
    finally:
        _check(_close(handle))


@contextmanager
def _directory_handle(path: Path, *, writable=False):
    access = 0x20000 | 0x80 | (0x40000 if writable else 0)
    handle = _create(str(Path(path).absolute()), access, 3, None, 3, 0x02200000, None)
    if handle == c.c_void_p(-1).value:
        raise c.WinError(c.get_last_error())
    try:
        attributes = _AttributeTag()
        _check(_info(handle, 9, c.byref(attributes), c.sizeof(attributes)))
        if not attributes.attributes & 0x10 or attributes.attributes & 0x400:
            raise OSError("Runtime private directory must be an ordinary directory")
        yield handle
    finally:
        _check(_close(handle))


def _security_view(handle):
    acl, descriptor = w.LPVOID(), w.LPVOID()
    _check_status(_get(handle, 1, 4, None, None, c.byref(acl), None, c.byref(descriptor)))
    try:
        control, revision = w.WORD(), w.DWORD()
        _check(_control(descriptor, c.byref(control), c.byref(revision)))
        if not acl:
            raise OSError("Runtime private directory has no access restriction")
        header = c.cast(acl, c.POINTER(_AclHeader)).contents
        if header.count > 64:
            raise OSError("Unexpected Runtime directory access control")
        entries = []
        for index in range(header.count):
            pointer = w.LPVOID()
            _check(_ace(acl, index, c.byref(pointer)))
            ace = c.cast(pointer, c.POINTER(_AceHeader)).contents
            if ace.kind != 0 or ace.size < 12:
                raise OSError("Unexpected Runtime directory access entry")
            entries.append((_sid_string(w.LPVOID(pointer.value + 8)), ace.mask, ace.flags))
        return bool(control.value & 0x1000), tuple(entries)
    finally:
        _free(descriptor)


def inspect_directory(path: Path):
    """Return actual DACL protection and entries; no file content is read."""
    with _directory_handle(path) as handle:
        return _security_view(handle)


def protect_directory(path: Path) -> None:
    """Restrict a newly allocated empty directory before private material is written."""
    trustees = tuple(dict.fromkeys((current_user_sid(), "S-1-5-18", "S-1-5-32-544")))
    descriptor = w.LPVOID()
    sddl = "D:P" + "".join(f"(A;OICI;FA;;;{sid})" for sid in trustees)
    _check(_convert(sddl, 1, c.byref(descriptor), None))
    try:
        present, defaulted, acl = w.BOOL(), w.BOOL(), w.LPVOID()
        _check(_dacl(descriptor, c.byref(present), c.byref(acl), c.byref(defaulted)))
        if not present.value or not acl:
            raise OSError("Runtime directory DACL construction failed")
        with _directory_handle(path, writable=True) as handle:
            _check_status(_set(handle, 1, 0x80000004, None, None, acl, None))
            protected, entries = _security_view(handle)
            expected = {(sid, _FULL_CONTROL, 3) for sid in trustees}
            if not protected or len(entries) != len(expected) or set(entries) != expected:
                raise OSError("Runtime directory access control could not be verified")
    finally:
        _free(descriptor)


def create_private_directory(*, prefix: str, parent: Path | None = None) -> Path:
    directory = Path(tempfile.mkdtemp(prefix=prefix, dir=parent)).absolute()
    try:
        protect_directory(directory)
        return directory.resolve(strict=True)
    except BaseException as failure:
        try:
            directory.rmdir()
        except OSError as cleanup:
            raise OSError("Runtime private directory setup failed and its empty directory was retained") from cleanup
        raise


__all__: list[str] = []

