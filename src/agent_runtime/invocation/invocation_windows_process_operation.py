"""Native Windows CLI processes created inside one Runtime-owned Job object.

Each root process is created suspended, with Job membership assigned during
creation (PROC_THREAD_ATTRIBUTE_JOB_LIST), so there is no create-then-assign
gap. The unnamed Job kills its members when its last handle closes and allows
no breakaway; its handle stays in this process and is never inherited. Only the
three standard pipe ends are inherited (PROC_THREAD_ATTRIBUTE_HANDLE_LIST). The
child's first instruction runs only after membership and the parent streams are
ready. A setup step that fails stops anything already created before raising.
Job ownership is process ownership, not filesystem or network isolation. This
module is imported only by WindowsHostPlatform.
"""

from __future__ import annotations

from collections.abc import Mapping
import ctypes as c
from ctypes import wintypes as w
import errno
import msvcrt
import os
from pathlib import Path
import struct
import subprocess
import threading
import time


class _StartupInfo(c.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                ("x", w.DWORD), ("y", w.DWORD), ("x_size", w.DWORD), ("y_size", w.DWORD),
                ("x_chars", w.DWORD), ("y_chars", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
                ("show_window", w.WORD), ("reserved2_size", w.WORD), ("reserved2", c.c_void_p),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]


class _StartupInfoEx(c.Structure):
    _fields_ = [("startup", _StartupInfo), ("attributes", c.c_void_p)]


class _ProcessInformation(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("process_id", w.DWORD), ("thread_id", w.DWORD)]


class _BasicLimits(c.Structure):
    _fields_ = [("per_process_user_time", c.c_int64), ("per_job_user_time", c.c_int64),
                ("flags", w.DWORD), ("minimum_working_set", c.c_size_t), ("maximum_working_set", c.c_size_t),
                ("active_process_limit", w.DWORD), ("affinity", c.c_size_t),
                ("priority_class", w.DWORD), ("scheduling_class", w.DWORD)]


class _IoCounters(c.Structure):
    _fields_ = [(name, c.c_uint64) for name in ("reads", "writes", "others", "read_bytes", "write_bytes",
                                                 "other_bytes")]


class _ExtendedLimits(c.Structure):
    _fields_ = [("basic", _BasicLimits), ("io", _IoCounters), ("process_memory", c.c_size_t),
                ("job_memory", c.c_size_t), ("peak_process_memory", c.c_size_t), ("peak_job_memory", c.c_size_t)]


class _Accounting(c.Structure):
    _fields_ = [("total_user_time", c.c_int64), ("total_kernel_time", c.c_int64),
                ("period_user_time", c.c_int64), ("period_kernel_time", c.c_int64),
                ("page_faults", w.DWORD), ("total_processes", w.DWORD), ("active_processes", w.DWORD),
                ("terminated_processes", w.DWORD)]


_kernel = c.WinDLL("kernel32", use_last_error=True)


def _function(name, args, result):
    function = getattr(_kernel, name)
    function.argtypes, function.restype = args, result
    return function


_create_pipe = _function("CreatePipe", [c.POINTER(w.HANDLE), c.POINTER(w.HANDLE), c.c_void_p, w.DWORD], w.BOOL)
_set_handle_information = _function("SetHandleInformation", [w.HANDLE, w.DWORD, w.DWORD], w.BOOL)
_get_handle_information = _function("GetHandleInformation", [w.HANDLE, c.POINTER(w.DWORD)], w.BOOL)
_close = _function("CloseHandle", [w.HANDLE], w.BOOL)
_create_job = _function("CreateJobObjectW", [c.c_void_p, w.LPCWSTR], w.HANDLE)
_set_job = _function("SetInformationJobObject", [w.HANDLE, c.c_int, c.c_void_p, w.DWORD], w.BOOL)
_query_job = _function("QueryInformationJobObject",
                       [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)], w.BOOL)
_terminate_job = _function("TerminateJobObject", [w.HANDLE, w.UINT], w.BOOL)
_process_in_job = _function("IsProcessInJob", [w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)], w.BOOL)
_initialize_attributes = _function("InitializeProcThreadAttributeList",
                                   [c.c_void_p, w.DWORD, w.DWORD, c.POINTER(c.c_size_t)], w.BOOL)
_update_attribute = _function("UpdateProcThreadAttribute",
                              [c.c_void_p, w.DWORD, c.c_size_t, c.c_void_p, c.c_size_t, c.c_void_p, c.c_void_p],
                              w.BOOL)
_delete_attributes = _function("DeleteProcThreadAttributeList", [c.c_void_p], None)
_create_process = _function("CreateProcessW",
                            [w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p, w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR,
                             c.c_void_p, c.POINTER(_ProcessInformation)], w.BOOL)
_resume_thread = _function("ResumeThread", [w.HANDLE], w.DWORD)
_wait_for = _function("WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD)
_exit_code = _function("GetExitCodeProcess", [w.HANDLE, c.POINTER(w.DWORD)], w.BOOL)

_HANDLE_FLAG_INHERIT = 0x1
_KILL_ON_JOB_CLOSE = 0x2000
_EXTENDED_LIMITS, _BASIC_ACCOUNTING, _PROCESS_ID_LIST = 9, 1, 3
_HANDLE_LIST, _JOB_LIST = 0x00020002, 0x0002000D
_USE_STANDARD_HANDLES = 0x100
_CREATION_FLAGS = 0x4 | 0x400 | 0x80000 | 0x08000000  # suspended, Unicode environment, extended, no window
_WAIT_OBJECT_0, _WAIT_TIMEOUT, _INFINITE = 0x0, 0x102, 0xFFFFFFFF
_INSUFFICIENT_BUFFER, _MORE_DATA = 122, 234
_TERMINATED_EXIT_CODE = 1  # The code TerminateProcess-based kill() reported on Windows before Jobs.
_STOP_SECONDS = 3.0
_SCRIPT_SUFFIXES = (".cmd", ".bat", ".ps1")
# Launcher and script extensions are refused, never dispatched; any other suffix is part of a name.
_REFUSED_SUFFIXES = frozenset((*_SCRIPT_SUFFIXES, ".com", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
                               ".msc", ".py", ".pyw"))


def _check(value):
    if not value:
        raise c.WinError(c.get_last_error())
    return value


def _environment_value(environment: Mapping, name: str):
    matches = [value for key, value in environment.items() if key.upper() == name.upper()]
    return matches[0] if matches else None


def native_program(argv, *, cwd, environment) -> str:
    """Return the absolute native .exe that argv[0] names, without shell interpretation.

    A bare name is searched only in the supplied environment's PATH, as itself if it
    already ends in .exe or with .exe appended. A name with a directory part is taken
    relative to cwd. Script launchers (.cmd, .bat, .ps1) are refused rather than run
    through an implicit interpreter; a caller can name a native interpreter instead.
    """
    name = argv[0]
    if not name:
        raise FileNotFoundError(errno.ENOENT, "CLI executable name is empty", name)
    refused = "Windows CLI process requires a native .exe; script or launcher dispatch is refused"
    suffix = Path(name).suffix.lower()
    if os.path.dirname(name) or os.path.isabs(name):
        candidate = Path(name) if os.path.isabs(name) else Path(cwd) / name
        if not candidate.is_file():
            raise FileNotFoundError(errno.ENOENT, "CLI executable does not exist", name)
        if suffix != ".exe":
            raise OSError(errno.ENOEXEC, refused, name)
        return os.path.abspath(candidate)
    if suffix in _REFUSED_SUFFIXES:
        raise OSError(errno.ENOEXEC, refused, name)
    executable = name if suffix == ".exe" else name + ".exe"
    scripts = False
    for directory in filter(None, (_environment_value(environment, "PATH") or "").split(os.pathsep)):
        candidate = Path(directory) / executable
        if candidate.is_file():
            return os.path.abspath(candidate)
        scripts = scripts or any((Path(directory) / (name + kind)).is_file() for kind in _SCRIPT_SUFFIXES)
    detail = "; a script launcher exists but its implicit dispatch is refused" if scripts else ""
    raise FileNotFoundError(errno.ENOENT, "No native .exe found on the supplied PATH" + detail, name)


def environment_block(environment) -> bytes:
    """Encode the exact environment as a sorted CREATE_UNICODE_ENVIRONMENT block."""
    if not isinstance(environment, Mapping):
        raise TypeError("CLI process environment must be a mapping")
    rows, seen = [], set()
    for key, value in environment.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TypeError("CLI process environment keys and values must be strings")
        if not key or "=" in key or "\0" in key or "\0" in value:
            raise ValueError("CLI process environment contains an invalid name or value")
        if key.upper() in seen:
            raise ValueError("CLI process environment names must be unique without regard to case")
        seen.add(key.upper())
        rows.append((key, value))
    rows.sort(key=lambda row: row[0].upper())
    text = "".join(f"{key}={value}\0" for key, value in rows) or "\0"
    return (text + "\0").encode("utf-16-le", "surrogatepass")


def _pipe():
    read, write = w.HANDLE(), w.HANDLE()
    _check(_create_pipe(c.byref(read), c.byref(write), None, 0))  # NULL attributes: not inheritable.
    return read.value, write.value


def _inheritable(handle) -> bool:
    flags = w.DWORD()
    _check(_get_handle_information(handle, c.byref(flags)))
    return bool(flags.value & _HANDLE_FLAG_INHERIT)


def job_limits(job) -> int:
    """Return the Job's actual basic limit flags."""
    limits = _ExtendedLimits()
    _check(_query_job(job, _EXTENDED_LIMITS, c.byref(limits), c.sizeof(limits), None))
    return limits.basic.flags


def _owned_job():
    job = _create_job(None, None)  # NULL attributes: the handle is not inheritable.
    if not job:
        raise c.WinError(c.get_last_error())
    try:
        limits = _ExtendedLimits()
        limits.basic.flags = _KILL_ON_JOB_CLOSE
        _check(_set_job(job, _EXTENDED_LIMITS, c.byref(limits), c.sizeof(limits)))
        if job_limits(job) != _KILL_ON_JOB_CLOSE or _inheritable(job):
            raise OSError("Runtime-owned Job limits could not be verified")
        return job
    except BaseException:
        _close(job)
        raise


def active_processes(job) -> int:
    """Number of processes currently associated with the Job."""
    accounting = _Accounting()
    _check(_query_job(job, _BASIC_ACCOUNTING, c.byref(accounting), c.sizeof(accounting), None))
    return accounting.active_processes


def job_process_ids(job) -> tuple[int, ...]:
    """Process identifiers currently in the Job; for verification, never for signaling."""
    capacity = 64
    while True:
        buffer = c.create_string_buffer(8 + capacity * c.sizeof(c.c_size_t))
        if _query_job(job, _PROCESS_ID_LIST, buffer, len(buffer), None):
            assigned, listed = struct.unpack_from("<LL", buffer, 0)
            return struct.unpack_from(f"<{listed}{'Q' if c.sizeof(c.c_size_t) == 8 else 'L'}", buffer, 8)
        error = c.get_last_error()
        if error != _MORE_DATA or capacity >= 65536:
            raise c.WinError(error)
        capacity *= 4


def _attribute_list(inherited, job):
    size = c.c_size_t()
    if not _initialize_attributes(None, 2, 0, c.byref(size)) and c.get_last_error() != _INSUFFICIENT_BUFFER:
        raise c.WinError(c.get_last_error())
    if not size.value:
        raise OSError("Process attribute list size is unavailable")
    buffer = c.create_string_buffer(size.value)
    _check(_initialize_attributes(buffer, 2, 0, c.byref(size)))
    handles = (w.HANDLE * len(inherited))(*inherited)
    jobs = (w.HANDLE * 1)(job)
    try:
        _check(_update_attribute(buffer, 0, _HANDLE_LIST, handles, c.sizeof(handles), None, None))
        _check(_update_attribute(buffer, 0, _JOB_LIST, jobs, c.sizeof(jobs), None, None))
    except BaseException:
        _delete_attributes(buffer)
        raise
    return buffer, handles, jobs  # The values must outlive the list.


def _verify_membership(process, job) -> None:
    inside = w.BOOL()
    _check(_process_in_job(process, job, c.byref(inside)))
    if not inside.value or active_processes(job) != 1:
        raise OSError("CLI process is not the only member of its Runtime-owned Job")


def _resume(thread) -> None:
    previous = _resume_thread(thread)
    if previous == 0xFFFFFFFF:
        raise c.WinError(c.get_last_error())
    if previous != 1:
        raise OSError("CLI primary thread was not suspended exactly once")


def _stop_job(job, process, seconds=_STOP_SECONDS) -> None:
    """Terminate every Job member, wait for the root, and require an empty Job within a bound.

    Success needs both the signaled root handle and zero active Job processes; a
    failed termination call matters only when that evidence cannot be obtained.
    """
    errors = []
    if not _terminate_job(job, _TERMINATED_EXIT_CODE):
        errors.append(f"Job termination failed: {c.WinError(c.get_last_error())}")
    deadline = time.monotonic() + seconds
    state = _wait_for(process, max(0, int((deadline - time.monotonic()) * 1000)))
    if state == _WAIT_TIMEOUT:
        errors.append("CLI process did not stop after Job termination")
    elif state != _WAIT_OBJECT_0:
        raise RuntimeError("; ".join([*errors, f"CLI process wait failed: {c.WinError(c.get_last_error())}"]))
    while True:
        try:
            remaining = active_processes(job)
        except OSError as exc:
            raise RuntimeError("; ".join([*errors, f"Job membership could not be confirmed: {exc}"])) from None
        if remaining == 0 and state == _WAIT_OBJECT_0:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("; ".join([*errors, f"Runtime-owned Job still has {remaining} active process(es)"]))
        time.sleep(0.01)


class WindowsJobProcess:
    """A created CLI root process with the Job that owns its whole process tree.

    Exposes what the shared runner consumes: pid, returncode, binary stdin, stdout
    and stderr, poll and wait. returncode is set only after the process handle is
    signaled and GetExitCodeProcess reports the actual native exit code.
    """

    def __init__(self, *, args, pid, process, job, stdin, stdout, stderr):
        self._lock = threading.Lock()
        self._released = False
        self.args, self.pid, self.returncode = args, pid, None
        self._process, self._job = process, job
        self.stdin, self.stdout, self.stderr = stdin, stdout, stderr

    def _record_exit(self) -> None:
        code = w.DWORD()
        _check(_exit_code(self._process, c.byref(code)))
        self.returncode = code.value

    def poll(self):
        with self._lock:
            if self.returncode is None and not self._released:
                state = _wait_for(self._process, 0)
                if state == _WAIT_OBJECT_0:
                    self._record_exit()
                elif state != _WAIT_TIMEOUT:
                    raise c.WinError(c.get_last_error())
            return self.returncode

    def wait(self, timeout=None):
        with self._lock:
            if self.returncode is not None:
                return self.returncode
            if self._released:
                raise OSError("CLI process handle was already released")
            process = self._process
        milliseconds = _INFINITE if timeout is None else max(0, min(int(timeout * 1000), _INFINITE - 1))
        state = _wait_for(process, milliseconds)
        if state == _WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(self.args, timeout)
        if state != _WAIT_OBJECT_0:
            raise c.WinError(c.get_last_error())
        with self._lock:
            if self.returncode is None:
                self._record_exit()
            return self.returncode

    def job_process_ids(self) -> tuple[int, ...]:
        with self._lock:
            if self._released:
                raise OSError("Runtime-owned Job was already released")
            return job_process_ids(self._job)

    def job_limits(self) -> int:
        with self._lock:
            if self._released:
                raise OSError("Runtime-owned Job was already released")
            return job_limits(self._job)

    def stop_tree(self) -> None:
        """Terminate remaining members and confirm the root exit and an empty Job."""
        with self._lock:
            if self._released:
                raise RuntimeError("Runtime-owned Job was already released before cleanup")
            process, job = self._process, self._job
        _stop_job(job, process)
        self.wait(timeout=0)  # Records the actual exit code of the signaled root.

    def release(self) -> None:
        """Close the process and Job handles; closing the Job kills any remaining member."""
        errors = []
        with self._lock:
            if self._released:
                return
            self._released = True
            handles, self._process, self._job = (self._process, self._job), None, None
        for handle in handles:
            if handle and not _close(handle):
                errors.append(str(c.WinError(c.get_last_error())))
        if errors:
            raise OSError("Native process handles could not be closed: " + "; ".join(errors))

    def __del__(self):
        # Best effort on unexpected object loss only; never evidence of verified cleanup.
        try:
            self.release()
        except Exception:
            pass


class WindowsProcessStartError(OSError):
    """Startup failed after a child existed; its Job was stopped before this was raised.

    cleanup_error is None only when the Job was confirmed empty.
    """

    def __init__(self, message: str, *, cleanup_error: str | None):
        super().__init__(message)
        self.process_created = True
        self.cleanup_error = cleanup_error


def create_job_process(argv, *, cwd, environment) -> WindowsJobProcess:
    """Create argv's native executable suspended in a new owned Job, then resume it.

    Nothing executes in the child unless pipes, the Job, the inherited-handle list
    and Job membership were all established and verified. A failure after the
    child exists terminates its Job and confirms closure before raising
    WindowsProcessStartError; earlier failures raise the native error unchanged.
    """
    if not isinstance(argv, (list, tuple)) or not argv:
        raise TypeError("CLI process argv must be a non-empty sequence of strings")
    argv = [os.fspath(value) if isinstance(value, os.PathLike) else value for value in argv]
    if not all(isinstance(value, str) for value in argv):
        raise TypeError("CLI process argv must be a non-empty sequence of strings")
    if any("\0" in value for value in argv):
        raise ValueError("CLI process argv contains an embedded null character")
    directory = os.path.abspath(os.fspath(cwd))
    if not os.path.isdir(directory):
        raise NotADirectoryError(errno.ENOTDIR, "CLI working directory is not a directory", directory)
    program = native_program(argv, cwd=directory, environment=environment)
    block = environment_block(environment)
    command = c.create_unicode_buffer(subprocess.list2cmdline([program, *argv[1:]]))
    owned, streams = [], []
    info, created = _ProcessInformation(), False
    try:
        for _ in range(3):
            owned.extend(_pipe())
        stdin_read, stdin_write, stdout_read, stdout_write, stderr_read, stderr_write = owned
        job = _owned_job()
        owned.append(job)
        inherited = (stdin_read, stdout_write, stderr_write)
        for handle in inherited:
            _check(_set_handle_information(handle, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT))
        if any(_inheritable(handle) for handle in (stdin_write, stdout_read, stderr_read, job)):
            raise OSError("A parent-only process handle is inheritable")
        attributes, *values = _attribute_list(inherited, job)
        try:
            startup = _StartupInfoEx()
            startup.startup.cb = c.sizeof(_StartupInfoEx)
            startup.startup.flags = _USE_STANDARD_HANDLES
            startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = inherited
            startup.attributes = c.addressof(attributes)
            variables = c.create_string_buffer(block, len(block))
            _check(_create_process(program, command, None, None, True, _CREATION_FLAGS, variables, directory,
                                   c.byref(startup), c.byref(info)))
            created = True
        finally:
            _delete_attributes(attributes)
            del values
        for handle in inherited:
            owned.remove(handle)
            _check(_close(handle))
        _verify_membership(info.process, job)
        for handle, mode in ((stdin_write, "wb"), (stdout_read, "rb"), (stderr_read, "rb")):
            descriptor = msvcrt.open_osfhandle(handle, 0)
            owned.remove(handle)  # The descriptor owns the handle from here.
            try:
                streams.append(open(descriptor, mode))
            except BaseException:
                os.close(descriptor)
                raise
        _resume(info.thread)
        _check(_close(info.thread))
        info.thread = None
        process = WindowsJobProcess(args=list(argv), pid=info.process_id, process=info.process, job=job,
                                    stdin=streams[0], stdout=streams[1], stderr=streams[2])
        owned.remove(job)  # The process object owns the Job from here.
        return process
    except BaseException as failure:
        cleanup_error = None
        if created:
            try:
                _stop_job(job, info.process)
            except Exception as exc:
                cleanup_error = str(exc)
        for stream in streams:
            try:
                stream.close()
            except OSError:
                pass
        for handle in (*owned, *((info.thread, info.process) if created else ())):
            if handle:
                _close(handle)  # Closing the Job also kills any member left behind.
        if not created or not isinstance(failure, Exception):
            raise
        raise WindowsProcessStartError(f"Windows CLI process startup failed: {failure}",
                                       cleanup_error=cleanup_error) from failure


__all__: list[str] = []
