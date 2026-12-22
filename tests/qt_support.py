"""Give the Qt tests an off-screen application, one display of a known size, their own settings file and stand-in data sources."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    windows_fonts = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
    if windows_fonts.is_dir():
        os.environ.setdefault("QT_QPA_FONTDIR", str(windows_fonts))

from PySide6.QtCore import QEvent  # noqa: E402  (the platform must be chosen before Qt loads)
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget  # noqa: E402

from monitor_app import codex_approval, monitor_preferences  # noqa: E402
from monitor_app.antigravity_hook import AntigravityStatus  # noqa: E402
from monitor_app.claude_status import ClaudeStatus  # noqa: E402
from monitor_app.claude_usage import ClaudeUsage  # noqa: E402
from monitor_app.codex_status import CodexStatus  # noqa: E402
from monitor_app.monitor_session_updates import MonitorSessionUpdates  # noqa: E402
from monitor_app.qt import main_window, window_frame  # noqa: E402

DISPLAY = (0, 0, 1000, 700)  # one display's work area: left, top, right, bottom


def qt_application() -> QApplication:
    return QApplication.instance() or QApplication([])


def shown_texts(widget: QWidget) -> dict[str, QWidget]:
    """Text of every label and button on screen under widget, with the widget that shows it."""
    parts = widget.findChildren(QLabel) + widget.findChildren(QPushButton)
    return {part.text(): part for part in parts if part.isVisible() and part.text()}


class QtTestCase(unittest.TestCase):
    """One display of a known size and a settings file of the test's own."""

    def setUp(self):
        self.app = qt_application()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.settings = Path(folder.name) / "settings.json"
        self.replace(monitor_preferences, "preferences_path", lambda: self.settings)
        self.replace(window_frame, "work_areas", lambda: (DISPLAY,))

    def replace(self, target, name, value):
        """Put value in place of target.name until the test ends."""
        patcher = patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def fake_sources(self):
        """Give the main window stand-ins for everything that reads usage and sessions.

        Sets self.sessions (the session states the window shows), self.poller and self.claude_poller (the usage
        workers), self.claude_usage (its .data is the Claude usage shown) and self.approval_watch (the Windows
        watcher of Codex approval prompts; the window makes one on Windows only).
        """
        self.sessions = Mock(spec=MonitorSessionUpdates, cl_status=ClaudeStatus(), ag_status=AntigravityStatus(),
                             gpt_status=CodexStatus())
        self.sessions.discovery_targets.return_value = {}
        self.poller = Mock()
        self.poller.thread.is_alive.return_value = False
        self.claude_poller = Mock()
        self.claude_usage = Mock(data=ClaudeUsage())
        self.session_updates = self.replace(main_window, "MonitorSessionUpdates", Mock(return_value=self.sessions))
        self.replace(main_window, "UsagePoller", Mock(return_value=self.poller))
        self.replace(main_window, "ClaudeUsagePoller", Mock(return_value=self.claude_poller))
        self.replace(main_window, "ClaudeUsageCache", Mock(return_value=self.claude_usage))
        from monitor_app import monitor_usage

        self.antigravity_fetch = self.replace(monitor_usage, "fetch_antigravity_usage", Mock(return_value=[]))
        self.approval_watch = Mock(spec=codex_approval.CodexApprovalWatch)
        self.replace(codex_approval, "CodexApprovalWatch", Mock(return_value=self.approval_watch))

    def settle(self):
        """Let queued layout work and height fits run."""
        for _ in range(3):
            self.app.processEvents()

    def wait_for(self, reached, what="what the test waits for"):
        """Turn the event loop until reached() is true, for work that ends on another thread."""
        deadline = time.monotonic() + 3
        while not reached() and time.monotonic() < deadline:
            QTest.qWait(5)
        self.assertTrue(reached(), f"{what} did not happen")

    def release(self, *objects):
        for item in objects:
            item.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
