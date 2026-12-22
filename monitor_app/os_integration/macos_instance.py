"""Keep one monitor running on macOS and pass a later launch's show request to the first one."""
from __future__ import annotations

import fcntl
import os
from typing import Callable

import objc
from Foundation import NSDistributedNotificationCenter, NSObject

from monitor_app.app_storage import data_directory


class AICLIMonitorShowRequestObserver(NSObject):
    @objc.typedSelector(b"v@:@")
    def showRequested_(self, _notification):
        self.on_show_request()


class InstanceLock:
    """on_show_request runs inside the Cocoa run loop of the main thread."""

    def __init__(self, mode: str, on_show_request: Callable[[], None]) -> None:
        self._lock_path = data_directory() / f"menubar-{mode}.lock"
        self._show_name = f"ai-cli-monitor.{os.getuid()}.{mode}.show"
        self._on_show_request = on_show_request
        self._center = NSDistributedNotificationCenter.defaultCenter()
        self._lock: int | None = None
        self._observer = None

    def acquire(self) -> bool:
        """True for the first launch. A later launch asks the first one to show its window and gets False."""
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock_path.open("a+b") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # A second launch can only reveal the existing window. No payload is transferred.
                self._center.postNotificationName_object_userInfo_deliverImmediately_(
                    self._show_name, None, None, True,
                )
                return False
            self._lock = os.dup(handle.fileno())  # The descriptor keeps the flock until close().
        self._observer = AICLIMonitorShowRequestObserver.alloc().init()
        self._observer.on_show_request = self._on_show_request
        self._center.addObserver_selector_name_object_(self._observer, "showRequested:", self._show_name, None)
        return True

    def close(self) -> None:
        if self._observer is not None:
            self._center.removeObserver_name_object_(self._observer, self._show_name, None)
            self._observer = None
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None
