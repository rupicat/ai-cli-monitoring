"""Decide which AI service the app brought to the front belongs to."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PureWindowsPath

# Executable names of the AI desktop apps, compared without case.
WINDOWS_SERVICES = {"claude.exe": "claude", "antigravity.exe": "antigravity"}
# The Codex desktop app ships inside ChatGPT.app on macOS.
MACOS_SERVICES = {"claude": "claude", "antigravity": "antigravity", "chatgpt": "codex", "codex": "codex"}


@dataclass(frozen=True)
class ServiceFocus:
    """The foreground service at the given time, or None for a different app."""

    provider: str | None
    through: float


def _is_windows_codex(path: PureWindowsPath) -> bool:
    # The Codex app runs as ChatGPT.exe inside its own Store package. The ChatGPT app itself does not count.
    return (path.name.casefold() == "chatgpt.exe"
            and any(part.casefold().startswith("openai.codex_") for part in path.parts[:-1]))


def focused_service(executable: str | None, *, windows: bool) -> str | None:
    """Service whose desktop app runs this executable, or None for other apps.

    Windows passes the full path of the foreground process. macOS passes the app's executable name.
    """
    if not executable:
        return None
    if windows:
        path = PureWindowsPath(executable)
        return "codex" if _is_windows_codex(path) else WINDOWS_SERVICES.get(path.name.casefold())
    return MACOS_SERVICES.get(executable.casefold())
