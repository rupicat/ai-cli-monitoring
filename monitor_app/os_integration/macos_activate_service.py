"""Bring a running macOS AI desktop application to the foreground."""
from __future__ import annotations

from AppKit import NSApplication, NSApplicationActivateIgnoringOtherApps, NSRunningApplication

BUNDLE_IDENTIFIERS = {
    "claude": "com.anthropic.claudefordesktop",
    "antigravity": "com.google.antigravity",
    "codex": "com.openai.codex",  # The unified ChatGPT app retains the Codex bundle identifier.
}


def activate_running_service(provider: str) -> bool:
    bundle_identifier = BUNDLE_IDENTIFIERS.get(provider)
    if bundle_identifier is None:
        return False
    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_identifier)
    if not apps:
        return False
    app = apps[0]
    yield_activation = getattr(NSApplication.sharedApplication(), "yieldActivationToApplication_", None)
    if yield_activation is not None:
        yield_activation(app)
        return bool(app.activateWithOptions_(0))
    return bool(app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps))
