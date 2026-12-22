"""Read explicit reasoning effort from a Windows Codex CLI invocation."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import PureWindowsPath
import re

_EFFORT = re.compile(r"""model_reasoning_effort\s*=\s*(["']?)(none|minimal|low|medium|high|xhigh|max|ultra)\1""")
_VALUE_OPTIONS = {
    "-m", "--model", "-C", "--cd", "-s", "--sandbox", "-p", "--profile",
    "-i", "--image", "-a", "--ask-for-approval", "-o", "--output-last-message",
    "--output-schema", "--add-dir", "--enable", "--disable", "--local-provider", "--thread-source",
}


def _effort_from_args(args: list[str]) -> str:
    is_exec = False
    effort = ""
    argv = iter(args)
    for arg in argv:
        option, equals, value = arg.partition("=")
        if arg == "--":
            break
        if arg == "exec" and not is_exec:
            is_exec = True
        elif arg == "resume" and is_exec:
            continue
        elif option in ("-c", "--config"):
            override = value if equals else next(argv, "")
            if override.partition("=")[0].strip() == "model_reasoning_effort":
                match = _EFFORT.fullmatch(override.strip())
                effort = match[2] if match else ""
        elif option in _VALUE_OPTIONS:
            if not equals:
                next(argv, None)
        elif not arg.startswith("-") or arg == "-":
            break  # A positional prompt or stdin marker ends the options we inspect.
    return effort if is_exec else ""


class _ProcessBasicInformation(ctypes.Structure):
    _fields_ = [
        ("exit_status", wintypes.LONG), ("peb", ctypes.c_void_p),
        ("affinity", ctypes.c_size_t), ("priority", wintypes.LONG),
        ("pid", ctypes.c_size_t), ("parent_pid", ctypes.c_size_t),
    ]


class _UnicodeString(ctypes.Structure):
    _fields_ = [("length", wintypes.USHORT), ("maximum_length", wintypes.USHORT), ("buffer", ctypes.c_void_p)]


def _command_arguments(query, process) -> list[str]:
    info_class = 60  # ProcessCommandLineInformation
    needed = wintypes.ULONG()
    query(process, info_class, None, 0, ctypes.byref(needed))
    if not ctypes.sizeof(_UnicodeString) <= needed.value <= 131072:
        return []
    buffer = ctypes.create_string_buffer(needed.value)
    if query(process, info_class, buffer, len(buffer), None) != 0:
        return []
    text = _UnicodeString.from_buffer(buffer)
    start = ctypes.addressof(buffer)
    if (not text.buffer or not start <= text.buffer < start + len(buffer)
            or text.buffer + text.length > start + len(buffer) or text.length % 2):
        return []

    split = ctypes.WinDLL("shell32").CommandLineToArgvW
    split.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    split.restype = ctypes.POINTER(wintypes.LPWSTR)
    count = ctypes.c_int()
    args = split(ctypes.wstring_at(text.buffer, text.length // 2), ctypes.byref(count))
    if not args:
        return []
    try:
        return args[1:count.value]
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = (ctypes.c_void_p,)
        free.restype = ctypes.c_void_p
        free(args)


def exec_effort() -> str:
    """Read only an explicit effort override from the hook's Codex CLI ancestor."""
    if os.name != "nt":
        return ""
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    )
    query = ctypes.WinDLL("ntdll").NtQueryInformationProcess
    query.argtypes = (wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG,
                      ctypes.POINTER(wintypes.ULONG))
    query.restype = wintypes.LONG

    pid = os.getppid()
    for _ in range(6):  # Codex can dispatch the hook through one or more shell processes.
        process = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            break
        try:
            path = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(path))
            if kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
                if PureWindowsPath(path.value).name.lower() == "codex.exe":
                    return _effort_from_args(_command_arguments(query, process))
            info = _ProcessBasicInformation()
            if query(process, 0, ctypes.byref(info), ctypes.sizeof(info), None) != 0 or info.parent_pid == pid:
                break
            pid = info.parent_pid
        finally:
            kernel.CloseHandle(process)
    return ""
