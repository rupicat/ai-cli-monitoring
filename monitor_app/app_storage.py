"""Locate the monitor’s local files."""
from __future__ import annotations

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
