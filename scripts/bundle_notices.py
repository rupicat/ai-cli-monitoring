"""Select and verify the original third-party notices shipped in each desktop bundle."""
from __future__ import annotations

from pathlib import Path


QT_NOTICE_VERSION = "6.12.1"


def third_party_notice_files(root: Path, platform: str) -> tuple[Path, ...]:
    """Return source paths relative to the project and the application resource root."""
    if platform not in ("windows", "macos"):
        raise ValueError("Third-party notices are defined for Windows and macOS.")
    qt = Path("licenses/qt/third-party")
    selected = []
    for directory in (qt / "common", qt / platform, Path("licenses/openssl")):
        files = sorted(path for path in (root / directory).rglob("*") if path.is_file())
        if not files:
            raise FileNotFoundError(f"Third-party notice directory is missing or empty: {directory}")
        selected.extend(path.relative_to(root) for path in files)
    return tuple(selected)


def check_third_party_notices(root: Path, resources: Path, platform: str) -> None:
    """Verify that packaging kept the original notice files and text."""
    for path in third_party_notice_files(root, platform):
        bundled = resources / path
        if not bundled.is_file():
            raise FileNotFoundError(f"Missing bundled third-party notice: {path}")
        if bundled.read_bytes() != (root / path).read_bytes():
            raise ValueError(f"Bundled third-party notice differs from its source: {path}")
