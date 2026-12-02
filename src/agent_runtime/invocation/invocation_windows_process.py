"""Create a native process already inside its own Job, with an exact handle allowlist.

Uses documented Windows 10+ PROC_THREAD_ATTRIBUTE_JOB_LIST, rather than a
post-start assignment or CPython's private primary-thread implementation.
"""
import ctypes as c
from ctypes import wintypes as w
import msvcrt
import os
import subprocess

from .invocation_windows_host_operation import (
    _function, _create_job, _close_handle, _terminate_job, native_program, WindowsCliProcessJob,
)
from .invocation_host_platform_selection import merge_environment


class _Startup(c.Structure):
    _fields_ = [("cb", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
                *[(name, w.DWORD) for name in ("x", "y", "width", "height", "cols", "rows", "fill", "flags")],
                ("show", w.WORD), ("reserved_size", w.WORD), ("reserved_bytes", w.LPVOID),
                ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE)]


class _StartupEx(c.Structure):
    _fields_ = [("startup", _Startup), ("attributes", w.LPVOID)]


class _ProcessInfo(c.Structure):
    _fields_ = [("process", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


class _BasicLimits(c.Structure):
    _fields_ = [("process_time", c.c_longlong), ("job_time", c.c_longlong), ("flags", w.DWORD),
                ("min_working", c.c_size_t), ("max_working", c.c_size_t), ("active_limit", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class _ExtendedLimits(c.Structure):
    _fields_ = [("basic", _BasicLimits), ("io", c.c_ulonglong * 6),
                *[(name, c.c_size_t) for name in ("process_memory", "job_memory", "peak_process", "peak_job")]]


_initialize = _function("InitializeProcThreadAttributeList", [w.LPVOID, w.DWORD, w.DWORD, c.POINTER(c.c_size_t)], w.BOOL)
_update = _function("UpdateProcThreadAttribute", [w.LPVOID, w.DWORD, c.c_size_t, w.LPVOID, c.c_size_t, w.LPVOID, w.LPVOID], w.BOOL)
_delete = _function("DeleteProcThreadAttributeList", [w.LPVOID], None)
_create = _function("CreateProcessW", [w.LPCWSTR, w.LPWSTR, w.LPVOID, w.LPVOID, w.BOOL, w.DWORD,
                                      w.LPVOID, w.LPCWSTR, c.POINTER(_StartupEx), c.POINTER(_ProcessInfo)], w.BOOL)
_wait = _function("WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD)
_exit_code = _function("GetExitCodeProcess", [w.HANDLE, c.POINTER(w.DWORD)], w.BOOL)
_terminate = _function("TerminateProcess", [w.HANDLE, w.UINT], w.BOOL)
_set_job = _function("SetInformationJobObject", [w.HANDLE, c.c_int, w.LPVOID, w.DWORD], w.BOOL)


class _Process:
    def __init__(self, argv, info, streams):
        self.args, self.pid, self._handle = argv, info.pid, info.process
        self.stdin, self.stdout, self.stderr = streams
        self.returncode = None

    def poll(self):
        if self.returncode is None:
            status = _wait(self._handle, 0)
            if status == 0:
                code = w.DWORD()
                if not _exit_code(self._handle, c.byref(code)):
                    raise c.WinError(c.get_last_error())
                self.returncode = code.value
            elif status != 258:
                raise c.WinError(c.get_last_error())
        return self.returncode

    def wait(self, timeout=None):
        if self.poll() is None:
            status = _wait(self._handle, 0xFFFFFFFF if timeout is None else min(0xFFFFFFFE, max(0, int(timeout * 1000))))
            if status == 258:
                raise subprocess.TimeoutExpired(self.args, timeout)
            if status != 0:
                raise c.WinError(c.get_last_error())
        return self.poll()

    def kill(self):
        if self.poll() is None and not _terminate(self._handle, 1):
            raise c.WinError(c.get_last_error())

    def __del__(self):
        handle = getattr(self, "_handle", None)
        if handle:
            self._handle = None
            _close_handle(handle)


def create_contained_process(argv, *, cwd, environment):
    environment = merge_environment(environment, {}, case_insensitive=True)
    program = native_program(argv, cwd=cwd, environment=environment)
    command = subprocess.list2cmdline(list(argv))
    if len(command) > 32766:
        raise ValueError("native command line exceeds the Windows limit")
    job = _create_job(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    descriptors, streams = [], []
    info = _ProcessInfo()
    attributes = None
    cleanup_errors = []
    failure = None
    def release(operation, label):
        try:
            operation()
        except BaseException as error:
            cleanup_errors.append(f"{label}: {error}")
    def close_handle(handle):
        if not _close_handle(handle):
            raise c.WinError(c.get_last_error())
    try:
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not _set_job(job, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        pairs = []
        for _ in range(3):
            pair = os.pipe()
            pairs.append(pair)
            descriptors.extend(pair)
        child = [pairs[0][0], pairs[1][1], pairs[2][1]]
        parent = [pairs[0][1], pairs[1][0], pairs[2][0]]
        for fd in child:
            os.set_inheritable(fd, True)
        handles = (w.HANDLE * 3)(*(msvcrt.get_osfhandle(fd) for fd in child))
        jobs = (w.HANDLE * 1)(job)
        size = c.c_size_t()
        _initialize(None, 2, 0, c.byref(size))
        buffer = c.create_string_buffer(size.value)
        if not _initialize(buffer, 2, 0, c.byref(size)):
            raise c.WinError(c.get_last_error())
        attributes = buffer
        for key, values in ((0x20002, handles), (0x2000D, jobs)):
            if not _update(attributes, 0, key, values, c.sizeof(values), None, None):
                raise c.WinError(c.get_last_error())
        startup = _StartupEx()
        startup.startup.cb = c.sizeof(startup)
        startup.startup.flags = 0x100  # STARTF_USESTDHANDLES
        startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = handles
        startup.attributes = c.cast(attributes, w.LPVOID)
        # Windows variables are case-insensitive; never pass duplicate spellings.
        env_block = c.create_unicode_buffer("\0".join(f"{key}={environment[key]}" for key in sorted(environment, key=str.upper)) + "\0\0")
        flags = 0x00080000 | 0x00000400 | subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        if not _create(program, c.create_unicode_buffer(command), None, None, True, flags,
                       env_block, str(cwd), c.byref(startup), c.byref(info)):
            raise c.WinError(c.get_last_error())
        _close_handle(info.thread)
        info.thread = None
        for fd in child:
            os.close(fd)
            descriptors.remove(fd)
        for fd, mode in zip(parent, ("wb", "rb", "rb")):
            streams.append(os.fdopen(fd, mode))
            descriptors.remove(fd)
        return _Process(argv, info, streams), WindowsCliProcessJob(job)
    except BaseException as exc:
        failure = exc
        if info.process:
            confirmed = False
            try:
                if not _terminate_job(job, 1):
                    cleanup_errors.append("created Job could not be terminated")
                confirmed = _wait(info.process, 3000) == 0
            except BaseException as error:
                cleanup_errors.append("process stop: " + str(error))
            finally:
                release(lambda: close_handle(info.process), "process handle close")
            if isinstance(exc, Exception):
                exc.process_created = True
                exc.cleanup_error = None if confirmed else "created process stop was not confirmed"
        for stream in streams:
            release(stream.close, "pipe close")
        release(lambda: close_handle(job), "Job handle close")
        raise
    finally:
        if attributes is not None:
            release(lambda: _delete(attributes), "attribute list release")
        if info.thread:
            release(lambda: close_handle(info.thread), "thread handle close")
        for fd in descriptors:
            release(lambda fd=fd: os.close(fd), "pipe descriptor close")
        if cleanup_errors and failure is not None:
            detail = "; ".join(filter(None, [getattr(failure, "cleanup_error", None), *cleanup_errors]))
            if isinstance(failure, Exception):
                failure.cleanup_error = detail
            else:
                failure.add_note(detail)
