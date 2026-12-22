"""Show the tray or menu bar icon with its menu and notifications, and report what the user chose as a signal."""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from monitor_app.monitor_i18n import text

# (command, label key) in menu order; None draws a separator. A click on the macOS icon opens the menu,
# so that menu also hides the window; a click on the Windows icon shows the window.
if sys.platform == "darwin":
    MENU_ITEMS = (("show", "app.open"), ("hide", "app.hide_menubar"), ("refresh", "app.refresh"),
                  ("restart", "app.restart"), ("quit", "app.quit"))
else:
    MENU_ITEMS = (("show", "app.open"), ("restart", "app.restart"), None, ("quit", "app.quit"))


class MonitorTray(QObject):
    """The icon and its menu. It knows nothing about the window: it only emits the chosen command."""

    selected = Signal(str)  # "show", "hide", "refresh", "restart" or "quit"

    def __init__(self, icon: Path, language: str, *, demo: bool, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("monitor_tray")
        self._demo = demo
        self._icon = QSystemTrayIcon(QIcon(str(icon)), self)
        self._menu = QMenu()
        self._actions: dict[str, QAction] = {}
        for item in MENU_ITEMS:
            if item is None:
                self._menu.addSeparator()
                continue
            command, _key = item
            action = self._menu.addAction("")
            action.setObjectName(f"tray_{command}")
            action.triggered.connect(lambda _checked=False, chosen=command: self.selected.emit(chosen))
            self._actions[command] = action
        self._icon.setContextMenu(self._menu)
        if sys.platform != "darwin":
            self._icon.activated.connect(self._icon_clicked)
        self.set_language(language)

    @property
    def available(self) -> bool:
        """False where the desktop has no tray, so the window must not hide with no way back."""
        return QSystemTrayIcon.isSystemTrayAvailable()

    def action(self, command: str) -> QAction:
        return self._actions[command]

    def set_language(self, language: str) -> None:
        for item in MENU_ITEMS:
            if item is not None:
                command, key = item
                self._actions[command].setText(text(language, key))
        self._icon.setToolTip(text(language, "app.demo_title" if self._demo else "app.title"))

    def show(self) -> None:
        self._icon.show()

    def show_notification(self, title: str, message: str, *, silent: bool = False) -> None:
        """Show a notification, suppressing the Windows balloon's own sound when requested."""
        if not self._icon.isVisible() or not QSystemTrayIcon.supportsMessages():
            return
        if silent and sys.platform == "win32":
            from monitor_app.os_integration.windows_tray_notification import show_silent_notification

            show_silent_notification(title, message)
        else:
            self._icon.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information)

    def show_quota_notification(self, title: str, message: str) -> None:
        self.show_notification(title, message, silent=True)

    def close(self) -> None:
        self._icon.hide()
        self._menu.deleteLater()
        self.deleteLater()

    def _icon_clicked(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        clicks = (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick)
        if reason in clicks:
            self.selected.emit("show")
