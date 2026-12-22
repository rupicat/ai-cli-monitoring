"""Save the options the user applied: the settings file together with the Windows autostart shortcut."""
from __future__ import annotations

import subprocess
from dataclasses import fields

from monitor_app import startup_shortcut
from monitor_app.monitor_i18n import Message
from monitor_app.monitor_preferences import WINDOW_OWNED, Preferences, update_preferences


def save_display_options(updated: Preferences, autostart_before: bool, autostart_after: bool, *,
                         capture_height: bool = False) -> None:
    """Write the settings and switch autostart; when the settings cannot be written, autostart goes back.

    Placement and pins stay as saved, except for the starting height when switching to manual resizing.
    Raises OSError or subprocess.SubprocessError. Nothing is written when autostart cannot be switched.
    """
    changed = autostart_before != autostart_after
    if changed:
        startup_shortcut.set_autostart(autostart_after)
    try:
        changes = {field.name: getattr(updated, field.name) for field in fields(updated)
                   if field.name not in WINDOW_OWNED}
        if capture_height:
            changes["window_height"] = updated.window_height
        update_preferences(changes)
    except OSError:
        if changed:
            try:
                startup_shortcut.set_autostart(autostart_before)
            except (OSError, subprocess.SubprocessError) as exc:
                raise OSError(Message("options.rollback_failed")) from exc
        raise
