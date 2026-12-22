"""Open a fixed AI desktop app on request from a local integration."""
from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence

from monitor_app.os_integration.activate_service import activate_service

SERVICES = ("claude", "codex", "antigravity")


def open_service(provider: str) -> bool:
    """Bring a running app forward or ask the operating system to open its installed app."""
    if provider not in SERVICES:
        return False
    try:
        if sys.platform == "win32":
            from monitor_app.os_integration.windows_open_service import open_installed_service

            return activate_service(provider) or open_installed_service(provider)
        if sys.platform == "darwin":
            from monitor_app.os_integration.macos_activate_service import BUNDLE_IDENTIFIERS

            return subprocess.run(
                ["/usr/bin/open", "-b", BUNDLE_IDENTIFIERS[provider]], timeout=6,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
    return False


def open_service_command(argv: Sequence[str]) -> int | None:
    """Handle the local integration's service launch command, before logging or starting the monitor."""
    if not argv or argv[0] != "--open-service":
        return None
    if len(argv) != 2 or argv[1] not in SERVICES:
        return 2
    return 0 if open_service(argv[1]) else 1
