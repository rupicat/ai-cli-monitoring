"""Watch which app becomes active on macOS and report the AI service it belongs to."""
from __future__ import annotations

import time
from typing import Callable

import objc
from AppKit import NSWorkspace, NSWorkspaceApplicationKey, NSWorkspaceDidActivateApplicationNotification
from Foundation import NSObject

from monitor_app.service_focus import ServiceFocus, focused_service


def application_service(app) -> str | None:
    url = app.executableURL() if app is not None else None
    return focused_service(str(url.lastPathComponent()) if url is not None else None, windows=False)


class AICLIMonitorAppSwitchObserver(NSObject):
    @objc.typedSelector(b"v@:@")
    def applicationActivated_(self, notification):
        app = notification.userInfo().get(NSWorkspaceApplicationKey)
        self.on_switch(ServiceFocus(application_service(app), time.time()))


class AppSwitchWatch:
    """on_switch runs inside the Cocoa run loop of the main thread."""

    def __init__(self) -> None:
        self._observer = None

    def start(self, on_switch: Callable[[ServiceFocus], None]) -> None:
        self.stop()
        self._observer = AICLIMonitorAppSwitchObserver.alloc().init()
        self._observer.on_switch = on_switch
        NSWorkspace.sharedWorkspace().notificationCenter().addObserver_selector_name_object_(
            self._observer, "applicationActivated:", NSWorkspaceDidActivateApplicationNotification, None,
        )

    def current_service(self) -> str | None:
        return application_service(NSWorkspace.sharedWorkspace().frontmostApplication())

    def stop(self) -> None:
        if self._observer is not None:
            NSWorkspace.sharedWorkspace().notificationCenter().removeObserver_(self._observer)
            self._observer = None
