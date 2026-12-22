"""Manage the monitor’s process lifecycle.

- ``bind_children()``: put this process in a Windows job object that closes its child
  processes (codex app-server, the Claude ``/usage`` probe) when the app ends, even on a crash or
  forced end.
- ``relaunch()``: start a new copy of the app for "앱 재시작".
The Windows job object keeps the child processes tied to the app lifetime.
"""
from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x100
_job_handle = None


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _BasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    return kernel


def _set_kill_on_close(kernel, job, enabled: bool) -> bool:
    info = _ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE if enabled else 0
    return bool(kernel.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)))


def bind_children() -> bool:
    """Close every child process together with this app. Returns True when active."""
    global _job_handle
    if os.name != "nt" or _job_handle is not None:
        return _job_handle is not None
    job = None
    try:
        kernel = _kernel()
        job = kernel.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        if not _set_kill_on_close(kernel, job, True) or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
            raise ctypes.WinError(ctypes.get_last_error())
        # Keep the job open for the lifetime of the process.
        _job_handle = job
        job = None
        logging.info("CHILD_JOB_READY")
        return True
    except OSError:
        logging.exception("CHILD_JOB_FAILED")
        return False
    finally:
        if job:
            kernel.CloseHandle(job)


def limit_child_memory(pid: int, byte_limit: int) -> None:
    """Apply a committed-memory limit to a Windows child process."""
    kernel = _kernel()
    process = kernel.OpenProcess(0x0101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    if not process:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        job = kernel.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = _ExtendedLimit()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_PROCESS_MEMORY
            info.ProcessMemoryLimit = byte_limit
            if not kernel.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                                  ctypes.byref(info), ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not kernel.AssignProcessToJobObject(job, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(job)  # The job survives until its associated process exits.
    finally:
        kernel.CloseHandle(process)


def launch_command(argv: list[str] | None = None) -> list[str]:
    """Command that starts this app again with the same options."""
    args = list(sys.argv[1:] if argv is None else argv)
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    script = Path(sys.argv[0]).resolve()
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    return [str(windowless if windowless.exists() else python), str(script), *args]


def relaunch() -> None:
    """Start a new copy of the app. Call after the tray (single-instance lock) is released."""
    if _job_handle is not None:
        # The new copy starts inside this job; stop the job from closing it when this copy exits.
        _set_kill_on_close(_kernel(), _job_handle, False)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("_PYI", "_MEI"))}
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    command = launch_command()
    folder = Path(command[0] if getattr(sys, "frozen", False) else command[1]).parent
    subprocess.Popen(command, env=env, cwd=str(folder), creationflags=flags, close_fds=True)
    logging.info("RELAUNCHED")
