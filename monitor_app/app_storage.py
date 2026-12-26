"""Locate the monitor’s local files."""
from __future__ import annotations

import os
import sys
from pathlib import Path

def application_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resource_directory() -> Path:
    """Find bundled resources or the source repository's resource root."""
    bundled = getattr(sys, "_MEIPASS", None)
    return Path(bundled) if bundled else application_directory()


def data_directory() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "AI CLI Monitor" / "data"
    return application_directory() / "data"


def file_stamp(path: Path) -> tuple[int, int]:
    try:
        stat = path.stat()
    except OSError:
        return 0, 0
    return stat.st_mtime_ns, stat.st_size


def comparable_local_path(resolved: Path) -> Path:
    """Compare resolved Windows paths independent of their extended-length spelling."""
    if os.name == "nt":
        text = str(resolved)
        if text.lower().startswith("\\\\?\\unc\\"):
            return Path("\\\\" + text[8:])
        if text.startswith("\\\\?\\") and Path(text[4:]).is_absolute():
            return Path(text[4:])
    return resolved
