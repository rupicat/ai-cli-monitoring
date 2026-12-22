"""Manage the monitor’s Windows Startup shortcut."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from monitor_app.monitor_i18n import Message
from monitor_app.process_job import launch_command

AUTOSTART_NAME = "AI CLI 모니터"


def autostart_command() -> str:
    return subprocess.list2cmdline(autostart_launch_command())


def startup_folder() -> Path:
    """The current user's Startup folder (shell:startup)."""
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def startup_shortcut() -> Path:
    return startup_folder() / f"{AUTOSTART_NAME}.lnk"


def autostart_enabled() -> bool:
    """True when the Startup folder has this app's shortcut."""
    if os.name != "nt":
        return False
    return startup_shortcut().is_file()


APP_EXE_NAME = "AI CLI 모니터.exe"


def autostart_launch_command() -> list[str]:
    """What the Startup shortcut runs: the built exe when it sits next to the app, even if this copy runs from source."""
    if not getattr(sys, "frozen", False):
        exe = Path(sys.argv[0]).resolve().parent / APP_EXE_NAME
        if exe.is_file():
            return [str(exe)]
    return launch_command([])


def _create_shortcut(link: Path) -> None:
    """Make a .lnk with WScript.Shell (Windows built-in). Paths travel as base64 to keep Korean names intact."""
    import base64
    from tempfile import TemporaryDirectory

    command = autostart_launch_command()
    target, arguments = command[0], subprocess.list2cmdline(command[1:])
    def literal(text: str) -> str:
        return "[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('%s'))" % base64.b64encode(text.encode("utf-8")).decode("ascii")
    link.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=link.parent, prefix="monitor-shortcut-") as directory:
        staged = Path(directory) / link.name
        script = (
            f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({literal(str(staged))});"
            f"$s.TargetPath = {literal(target)};"
            f"$s.Arguments = {literal(arguments)};"
            f"$s.WorkingDirectory = {literal(str(Path(command[-1] if len(command) > 1 else target).parent))};"
            f"$s.IconLocation = {literal(target)};"
            "$s.Save()"
        )
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                       check=True, capture_output=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not staged.is_file():
            raise OSError(Message("options.shortcut_failed", path=link))
        staged.replace(link)


def set_autostart(enabled: bool) -> None:
    """Add or remove this app's shortcut in the current user's Startup folder."""
    if os.name != "nt":
        return
    link = startup_shortcut()
    if enabled:
        _create_shortcut(link)
    elif link.exists():
        link.unlink()
    logging.info("AUTOSTART_SET enabled=%s", enabled)
