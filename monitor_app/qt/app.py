"""Create the Qt application, connect the instance lock, tray and app-switch watch to the monitor window and return how it ended."""
from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import QApplication

from monitor_app import process_job, startup_shortcut
from monitor_app.app_storage import application_directory, resource_directory
from monitor_app.integration_status import IntegrationStatusPublisher
from monitor_app.monitor_preferences import load_preferences
from monitor_app.qt.main_window import MainWindow
from monitor_app.qt.tray import MonitorTray

QUIT, RESTART, ALREADY_RUNNING = "quit", "restart", "already_running"
QUEUED = Qt.ConnectionType.QueuedConnection


class SystemRequests(QObject):
    """Hand what the operating system reports, on whatever thread, to the Qt thread as signals."""

    show_requested = Signal()  # a later launch asked this one to show its window
    service_focused = Signal(object)  # ServiceFocus: the foreground service changed
    foreground_changed = Signal()  # Windows: another window came to the front
    quit_requested = Signal()  # the system asked the app to quit (macOS Quit menu, logout)
    activated = Signal()  # macOS: the user turned to this app, for one by clicking its Dock icon

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Quit:
            # Qt would close the windows and leave the loop at once; the window shuts down in its own order.
            self.quit_requested.emit()
            return True
        if kind == QEvent.Type.ApplicationActivate and sys.platform == "darwin":
            self.activated.emit()
        return False


def instance_lock(demo: bool, on_show_request: Callable[[], None]) -> Any:
    if os.name == "nt":
        from monitor_app.os_integration.windows_instance import InstanceLock

        identity = str(application_directory() / "ai_cli_monitor.py") + (":demo" if demo else "")
        return InstanceLock(identity, on_show_request)
    if sys.platform == "darwin":
        from monitor_app.os_integration.macos_instance import InstanceLock

        return InstanceLock("demo" if demo else "app", on_show_request)
    return None


def start_app_switch_watch(requests: SystemRequests) -> Any:
    if os.name == "nt":
        from monitor_app.os_integration.windows_app_switch import AppSwitchWatch

        watch = AppSwitchWatch()
        if watch.start(requests.service_focused.emit, on_foreground=requests.foreground_changed.emit):
            return watch
        watch.stop()
        return None
    if sys.platform == "darwin":
        from monitor_app.os_integration.macos_app_switch import AppSwitchWatch

        watch = AppSwitchWatch()
        watch.start(requests.service_focused.emit)
        return watch
    return None


def run_app(demo: bool = False) -> str:
    """Run the monitor until the user quits or restarts it.

    Returns "quit", "restart", or "already_running" when another copy holds the lock and was asked to show itself.
    """
    listeners: list[SystemRequests] = []  # filled once the Qt application exists; Qt objects must not come first

    def show_requested() -> None:
        if listeners:
            listeners[0].show_requested.emit()

    lock = instance_lock(demo, show_requested)
    try:
        if lock is not None and not lock.acquire():
            return ALREADY_RUNNING
        process_job.bind_children()  # codex app-server and the Claude query end together with the app
        if os.name == "nt" and not demo:
            logging.info("AUTOSTART enabled=%s", startup_shortcut.autostart_enabled())
        return _run_window(demo, listeners)
    finally:
        listeners.clear()
        if lock is not None:
            lock.close()


def connect_integration_status(window: MainWindow) -> IntegrationStatusPublisher | None:
    """Connect the live window's snapshots and give the app ownership of the publisher."""
    if window.demo:
        return None
    publisher = IntegrationStatusPublisher()
    window.usage_refreshed.connect(publisher.set_usage)
    window.status_refreshed.connect(publisher.refresh)
    window.closing_started.connect(publisher.close)
    return publisher


def _run_window(demo: bool, listeners: list[SystemRequests]) -> str:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    requests = SystemRequests()
    listeners.append(requests)
    icon = resource_directory() / ("ai-cli-monitor.ico" if os.name == "nt" else "assets/ai-cli-monitor.png")
    tray = window = watch = publisher = None
    results: list[str] = []

    def finish(result: str) -> None:
        results.append(result)
        app.exit()

    try:
        tray = MonitorTray(icon, load_preferences().language, demo=demo, parent=app)
        window = MainWindow(demo=demo, has_tray=tray.available, notifier=tray)
        publisher = connect_integration_status(window)
        window.finished.connect(finish)
        tray.selected.connect(window.handle_command)
        window.language_changed.connect(tray.set_language)
        requests.show_requested.connect(window.show, QUEUED)
        requests.service_focused.connect(window.service_focused, QUEUED)
        requests.foreground_changed.connect(window.keep_on_top, QUEUED)
        requests.quit_requested.connect(window.shutdown, QUEUED)
        requests.activated.connect(window.show_if_hidden, QUEUED)
        app.installEventFilter(requests)
        watch = start_app_switch_watch(requests)
        if watch is not None and not demo:
            window.watch_completion_focus(watch.current_service)
        tray.show()
        window.show()
        logging.info("GUI_READY demo=%s tray=%s", demo, tray.available)
        app.exec()
        if not results:
            logging.warning("GUI_LOOP_EXIT without a shutdown request")
    finally:
        app.removeEventFilter(requests)
        if publisher is not None:
            publisher.close()
        if watch is not None:
            watch.stop()
        if tray is not None:
            tray.close()
        if window is not None:
            window.close()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return results[-1] if results else QUIT
