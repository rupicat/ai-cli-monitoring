"""Manage AI CLI Monitor's user-level hook registrations."""
from __future__ import annotations

import base64
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shlex
import subprocess
import sys
from tempfile import NamedTemporaryFile
from typing import Any

from monitor_app.app_storage import application_directory, data_directory
from monitor_app.codex_hook import HOOK_EVENTS
from monitor_app.monitor_i18n import Message
from monitor_app.status_store import status_file_lock


HOOK_EXE = "ai-cli-monitor-hook.exe"
HOOK_SCRIPT = "ai_cli_monitor_hook.py"
POWERSHELL_STATUSLINE = "powershell.exe -NoProfile -NonInteractive -EncodedCommand "
ANTIGRAVITY_GROUP = "ai-cli-monitor-status"
CLAUDE_EVENTS = ("UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure",
                 "Notification", "Stop", "StopFailure", "SessionEnd")
ANTIGRAVITY_EVENTS = ("PreInvocation", "PreToolUse", "PostToolUse", "Stop")


def _object(pairs: list[tuple[str, Any]]) -> dict:
    data: dict = {}
    for name, value in pairs:
        if name in data:
            raise ValueError(Message("integration.error.duplicate_key"))
        data[name] = value
    return data


def _read(path: Path) -> tuple[bytes | None, dict]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, {}
    try:
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(Message("integration.error.bad_json", file=path.name)) from exc
    if not isinstance(data, dict):
        raise ValueError(Message("integration.error.bad_object", file=path.name))
    return raw, data


def _publish_new(temporary: Path, path: Path) -> None:
    """Publish a staged file only if no writer has already created the destination."""
    if os.name == "nt":
        temporary.rename(path)
    else:
        os.link(temporary, path)
        temporary.unlink()


def _replace_with_backup(temporary: Path, path: Path, backup: Path) -> None:
    """Keep the actual displaced file, including writes after the comparison."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        replace_file = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        replace_file.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                 wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID)
        replace_file.restype = wintypes.BOOL
        if replace_file(str(path), str(temporary), str(backup), 0, None, None):
            return
        error = ctypes.WinError(ctypes.get_last_error())
    else:
        path.rename(backup)
        try:
            _publish_new(temporary, path)
            return
        except OSError as exc:
            error = exc

    if backup.exists():
        try:
            temporary.write_bytes(backup.read_bytes())
            _publish_new(temporary, path)
        except OSError:
            pass  # A newer file may already be present. The backup is kept either way.
        raise OSError(Message("integration.error.save_backup", backup=backup)) from error
    raise error


def _save(path: Path, original: bytes | None, data: dict) -> None:
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
        if _read(path)[0] != original:
            raise OSError(Message("integration.error.changed_elsewhere"))
        if original is None:
            try:
                _publish_new(temporary, path)
            except FileExistsError as exc:
                raise OSError(Message("integration.error.created_elsewhere")) from exc
            return

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        backup = path.with_name(f"{path.name}.ai-cli-monitor-{stamp}.bak")
        _replace_with_backup(temporary, path, backup)
        displaced = backup.read_bytes()
        if displaced == original:
            return

        recovery_backup = backup.with_suffix(".conflict.bak")
        try:
            if path.read_bytes() == payload:
                temporary.write_bytes(displaced)
                _replace_with_backup(temporary, path, recovery_backup)
                if recovery_backup.read_bytes() == payload:
                    recovery_backup.unlink()
        except OSError as exc:
            raise OSError(Message("integration.error.conflict_backup", backup=backup)) from exc
        locations = f"{backup}, {recovery_backup}" if recovery_backup.exists() else str(backup)
        raise OSError(Message("integration.error.conflict_retry", locations=locations))
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _is_claude_exec_hook(command: Any, args: list) -> bool:
    if not isinstance(command, str) or not PureWindowsPath(command).is_absolute():
        return False
    if PureWindowsPath(command).name.casefold() == HOOK_EXE and args == ["claude"]:
        return True
    return (len(args) == 3 and args[0] == "-B" and args[2] == "claude" and isinstance(args[1], str)
            and PureWindowsPath(args[1]).is_absolute() and PureWindowsPath(args[1]).name.casefold() == HOOK_SCRIPT)


def _powershell_call(args: list[str]) -> str:
    return "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in args)


def _owns(handler: Any, provider: str, *, statusline: bool = False) -> bool:
    if not isinstance(handler, dict) or handler.get("type", "command") != "command":
        return False
    mode = "claude-statusline" if statusline else provider
    if provider == "claude" and not statusline and isinstance(handler.get("args"), list):
        return _is_claude_exec_hook(handler.get("command"), handler["args"])
    for key in ("command", "commandWindows"):
        command = handler.get(key)
        if not isinstance(command, str):
            continue
        if statusline and command.startswith(POWERSHELL_STATUSLINE):
            try:
                command = base64.b64decode(command[len(POWERSHELL_STATUSLINE):], validate=True).decode("utf-16-le")
            except ValueError:
                continue
        command = command.replace("\\", "/").casefold()
        if re.search(rf'/({re.escape(HOOK_EXE)}|{re.escape(HOOK_SCRIPT)})[\'"]?\s+[\'"]?{mode}[\'"]?\s*$', command):
            return True
    return False


def _remove_owned(events: dict, provider: str) -> bool:
    changed = False
    for event, groups in list(events.items()):
        if not isinstance(groups, list):
            continue
        kept = []
        for group in groups:
            if _owns(group, provider):  # Antigravity invocation/stop handlers are ungrouped.
                continue
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if isinstance(handlers, list):
                others = [handler for handler in handlers if not _owns(handler, provider)]
                if others != handlers:
                    if others:
                        kept.append({**group, "hooks": others})
                    continue
            kept.append(group)
        if kept != groups:
            changed = True
            if kept:
                events[event] = kept
            else:
                del events[event]
    return changed


def _repair_events(events: dict, desired: dict, provider: str) -> None:
    """Repair monitor handlers at their original position within each event."""
    for event, groups in list(events.items()):
        if event not in desired:
            # Remove obsolete monitor handlers without disturbing other handlers.
            retired = {event: groups}
            if _remove_owned(retired, provider):
                if event in retired:
                    events[event] = retired[event]
                else:
                    del events[event]
    for event, groups in desired.items():
        canonical = groups[0]
        existing = events.get(event, [])
        if not isinstance(existing, list):
            raise ValueError(Message("integration.error.bad_event", event=event))
        repaired = []
        placed = False
        for group in existing:
            if _owns(group, provider):  # Ungrouped Antigravity handlers.
                if not placed:
                    repaired.append(canonical)
                    placed = True
                continue
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list) or not any(_owns(handler, provider) for handler in handlers):
                repaired.append(group)
                continue
            same_matcher = "hooks" in canonical and group.get("matcher") == canonical.get("matcher")
            kept = []
            for handler in handlers:
                if not _owns(handler, provider):
                    kept.append(handler)
                elif same_matcher and not placed:
                    kept.extend(canonical["hooks"])
                    placed = True
            if kept:
                repaired.append({**group, "hooks": kept})
            if not placed:
                repaired.append(canonical)
                placed = True
        if not placed:
            repaired.append(canonical)
        events[event] = repaired


def _integration_lock_target(path: Path) -> Path:
    key = hashlib.sha256(os.path.normcase(str(path.resolve())).encode("utf-8")).hexdigest()
    return data_directory() / "integration-locks" / key


def _runner() -> tuple[Path, ...]:
    if getattr(sys, "frozen", False):
        return (application_directory() / HOOK_EXE,)
    # Keep the virtual environment entry point on POSIX, where it may be a symlink.
    python = Path(sys.executable).absolute()
    if os.name == "nt":
        python = python.resolve()
        if python.name.lower() == "pythonw.exe":
            python = python.with_name("python.exe")
    return python, application_directory() / HOOK_SCRIPT


class IntegrationStatus(str, Enum):
    NOT_INSTALLED = "not_installed"
    REPAIR_NEEDED = "repair_needed"
    INSTALLED = "installed"
    DISABLED = "disabled"
    STATUSLINE_KEPT = "statusline_kept"
    CONFIGURATION_ERROR = "configuration_error"
    DEMO = "demo"


@dataclass(frozen=True)
class Integration:
    provider: str
    label: str
    path: Path

    def _command_args(self, *, statusline: bool = False) -> list[str]:
        mode = "claude-statusline" if statusline else self.provider
        exe, *scripts = _runner()
        return [str(exe), *(("-B", str(scripts[0])) if scripts else ()), mode]

    def _command(self, *, statusline: bool = False) -> str:
        args = self._command_args(statusline=statusline)
        if os.name == "nt":
            if self.provider == "codex":
                return _powershell_call(args)
            if self.provider == "antigravity":
                return subprocess.list2cmdline(args)
            if statusline:
                # The status line is shell-based. This ASCII command works from either Git Bash or PowerShell.
                payload = base64.b64encode(_powershell_call(args).encode("utf-16-le")).decode("ascii")
                return POWERSHELL_STATUSLINE + payload
        return shlex.join([Path(arg).as_posix() for arg in args[:-1]] + [args[-1]])

    def _events(self) -> dict:
        if self.provider == "claude" and os.name == "nt":
            exe, *args = self._command_args()
            handler = {"type": "command", "command": exe, "args": args, "onFailure": "continue"}
        else:
            handler = {"type": "command", "command": self._command()}
        if self.provider == "codex":
            handler["timeout"] = 3
            return {event: [{"matcher": "^request_user_input$", "hooks": [handler]}]
                    if event == "PreToolUse" else [{"hooks": [handler]}] for event in sorted(HOOK_EVENTS)}
        if self.provider == "claude":
            # Start-of-turn and tool registration must be recorded before Claude can raise a permission notice.
            return {event: [{"hooks": [{**handler, "async": True}] if event in ("PostToolUse", "PostToolUseFailure")
                                      else [handler]}] for event in CLAUDE_EVENTS}
        handler["timeout"] = 5
        return {event: [{"matcher": ".*", "hooks": [handler]}] if event in ("PreToolUse", "PostToolUse")
                else [handler] for event in ANTIGRAVITY_EVENTS}

    def _remove(self, data: dict) -> bool:
        if self.provider == "antigravity":
            changed = False
            for name, group in list(data.items()):
                if isinstance(group, dict) and _remove_owned(group, self.provider):
                    changed = True
                    if not group or (name == ANTIGRAVITY_GROUP
                                     and group.keys() <= {"enabled", "description"}):
                        del data[name]
            return changed
        hooks = data.get("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError(Message("integration.error.bad_hooks"))
        changed = _remove_owned(hooks, self.provider)
        if changed and not hooks:
            del data["hooks"]
        if self.provider == "claude" and _owns(data.get("statusLine"), "claude", statusline=True):
            del data["statusLine"]
            changed = True
        return changed

    def _repair(self, data: dict) -> None:
        events = self._events()
        if self.provider == "antigravity":
            current = data.get(ANTIGRAVITY_GROUP)
            current_probe = deepcopy(current)
            if ANTIGRAVITY_GROUP in data:
                if not isinstance(current_probe, dict) or not _remove_owned(current_probe, self.provider):
                    raise ValueError(Message("integration.error.duplicate_group"))
            if current is None:
                self._remove(data)
                data[ANTIGRAVITY_GROUP] = events
            else:
                # Keep the monitor group in place as other groups are cleaned.
                other = {key: value for key, value in data.items() if key != ANTIGRAVITY_GROUP}
                self._remove(other)
                for key in tuple(data):
                    if key != ANTIGRAVITY_GROUP and key not in other:
                        del data[key]
                _repair_events(current, events, self.provider)
            return
        hooks = data.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise ValueError(Message("integration.error.bad_hooks"))
        _repair_events(hooks, events, self.provider)
        if self.provider == "claude" and ("statusLine" not in data
                or _owns(data["statusLine"], "claude", statusline=True)):
            data["statusLine"] = {"type": "command", "command": self._command(statusline=True)}

    def status(self) -> IntegrationStatus:
        _, data = _read(self.path)
        candidate = deepcopy(data)
        if not self._remove(candidate):
            return IntegrationStatus.NOT_INSTALLED
        candidate = deepcopy(data)
        self._repair(candidate)
        if data != candidate or not all(path.is_file() for path in _runner()):
            return IntegrationStatus.REPAIR_NEEDED
        if self.provider == "antigravity" and data[ANTIGRAVITY_GROUP].get("enabled") is False:
            return IntegrationStatus.DISABLED
        if self.provider == "claude" and data.get("disableAllHooks") is True:
            return IntegrationStatus.DISABLED
        if self.provider == "claude" and not _owns(data.get("statusLine"), "claude", statusline=True):
            return IntegrationStatus.STATUSLINE_KEPT
        return IntegrationStatus.INSTALLED

    def apply(self, *, remove: bool = False) -> bool:
        if remove and not self.path.exists():
            return False
        if not remove and not all(path.is_file() for path in _runner()):
            raise FileNotFoundError(Message("integration.error.no_runner"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with status_file_lock(_integration_lock_target(self.path)):
            raw, original = _read(self.path)
            data = deepcopy(original)
            if remove:
                self._remove(data)
            else:
                self._repair(data)
            if data == original:
                return False
            _save(self.path, raw, data)
            return True


def integrations() -> tuple[Integration, ...]:
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser()
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude").expanduser()
    return (
        Integration("codex", "Codex", codex / "hooks.json"),
        Integration("claude", "Claude", claude / "settings.json"),
        Integration("antigravity", "Antigravity", home / ".gemini" / "config" / "hooks.json"),
    )
