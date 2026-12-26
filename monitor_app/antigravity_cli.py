"""Locate and launch the installed Antigravity CLI."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys


def find_agy_executable(env: dict[str, str]) -> str | None:
    path = env.get("PATH", os.defpath)
    # Select the native Windows executable to avoid invoking a batch-file shell.
    executable = shutil.which("agy.exe" if os.name == "nt" else "agy", path=path)
    if executable is not None:
        return os.path.abspath(executable)
    if os.name == "nt" and (local_app_data := env.get("LOCALAPPDATA")):
        candidate = Path(local_app_data) / "agy" / "bin" / "agy.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def launch_agy(command: list[str], cwd: str, env: dict[str, str], *, stdout: int) -> subprocess.Popen:
    """Start the installed CLI with its normal platform runtime search path."""
    # The installed CLI should use Windows' DLL search path, even when the monitor is bundled.
    bundle = getattr(sys, "_MEIPASS", None) if os.name == "nt" else None
    set_dll_directory = None
    if bundle:
        from ctypes import windll

        set_dll_directory = windll.kernel32.SetDllDirectoryW
        set_dll_directory(None)
    try:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.DEVNULL,
            cwd=cwd, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )
    finally:
        if set_dll_directory is not None:
            set_dll_directory(bundle)
