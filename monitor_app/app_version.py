"""Read and validate the shared application version."""

from pathlib import Path
import re

from monitor_app.app_storage import resource_directory


def read_app_version(path: Path | None = None) -> str:
    source = path if path is not None else resource_directory() / "VERSION"
    version = source.read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}", version):
        raise ValueError(f"{source.name} must contain a version in MAJOR.MINOR.PATCH format.")
    if any(int(part) > 65535 for part in version.split(".")):
        raise ValueError(f"{source.name} components must be at most 65535 for Windows version information.")
    return version
