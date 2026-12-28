"""Assemble the monitor window, refresh it every second and carry out tray and app-switch commands."""
from __future__ import annotations

import logging
import os
import queue
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QObject, QPoint, QSize, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QCursor, QIcon, QKeySequence, QPainter, QPaintEvent, QPalette, QPixmap, QShortcut
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QToolTip, QWidget

from monitor_app.claude_usage import ClaudeUsageCache, ClaudeUsagePoller
from monitor_app.codex_refresh import UsagePoller
from monitor_app.codex_session_store import codex_status_path
from monitor_app.completion_sound import play_alert_sound
from monitor_app.monitor_i18n import text
from monitor_app.monitor_preferences import THEMES, WINDOW_OWNED, Preferences, load_preferences, update_preferences
from monitor_app.monitor_quota_notifications import QuotaNotifications
from monitor_app.monitor_session_updates import MonitorSessionUpdates
from monitor_app.qt.session_record_watcher import SessionRecordWatcher
from monitor_app.monitor_usage import AntigravityUsageRefresh, UsageRefreshSchedule
from monitor_app.os_integration.activate_service import activate_service
from monitor_app.qt.completion_acknowledgment import CompletionAcknowledgment
from monitor_app.qt.monitor_window_views import MonitorWindowViews
from monitor_app.qt.options_window import OptionsWindow
from monitor_app.qt.pet_detail import PetDetail
from monitor_app.qt.pet_window import PetWindow, service_summary
from monitor_app.qt.section_header import SectionHeader, icon_pixmap
from monitor_app.qt.session_dot import SessionDots
from monitor_app.qt.session_list import SessionList
from monitor_app.qt.theme import SECTION_SIDE_PADDING, role_label, set_look, stylesheet
from monitor_app.qt.usage_panel import UsagePanel
from monitor_app.qt.window_frame import WindowFrame
from monitor_app.service_focus import ServiceFocus
from monitor_app.session_display import ag_badge_appearance, attention_rows, cl_badge_appearance, compact_session_badge
from monitor_app.session_tree import SessionRow

DARK_THEMES = ("navy", "black")
FIRST_REFRESH_MS, REFRESH_MS = 300, 1000


def options_icon(color: str) -> QIcon:
    """Two slider tracks with their stops, in the toolbar's color."""
    scale = 2  # drawn at twice the size, so it stays sharp on a dense display
    picture = QPixmap(16 * scale, 14 * scale)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.scale(scale, scale)
    for left, top, width, height in ((2, 4, 12, 1), (2, 9, 12, 1), (5, 2, 2, 5), (10, 7, 2, 5)):
        painter.fillRect(left, top, width, height, QColor(color))
    painter.end()
    picture.setDevicePixelRatio(scale)
    return QIcon(picture)


class ToolbarTitle(QLabel):
    """Fit the title between the icon and controls without widening the window."""

    def __init__(self, title: str) -> None:
        super().__init__(title)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setToolTip(title)

    def paintEvent(self, _event: QPaintEvent) -> None:
        bounds = self.contentsRect()
        title = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, bounds.width())
        with QPainter(self) as painter:
            self.style().drawItemText(painter, bounds, int(self.alignment()), self.palette(),
                                      self.isEnabled(), title, QPalette.ColorRole.WindowText)


class MainWindow(QObject):
    """The monitor window and what it does on a command. finished reports how it ended."""

    finished = Signal(str)  # "quit" or "restart", once the window has shut down
    language_changed = Signal(str)  # the language the user saved in the options, for the tray's labels
    status_refreshed = Signal(object, object, object, object)  # preferences and the three session snapshots
    usage_refreshed = Signal(object, object, object, object)  # quota readings and confirmed resets
    closing_started = Signal()
    _usage_stopped = Signal()  # from the shutdown thread: the Codex usage worker has ended

    def __init__(self, *, demo: bool, has_tray: bool, notifier: Any = None) -> None:
        """notifier.show_notification(title, message) announces a finished session; Windows only."""
        super().__init__()
        started_at = time.time()
        self.demo, self.has_tray = demo, has_tray
        self.prefs = load_preferences()
        if demo and not self.prefs.uses_automatic_height:
            self.prefs = replace(self.prefs, window_auto_height=True)
        self.closing = False
        self._result = "quit"
        self._stopping: threading.Thread | None = None
        self._record_watcher = None
        self._last_save: Future | None = None  # the options save still under way when the shutdown began
        self._attention_only = False
        self._completion_focus: tuple[str, float] | None = None
        self._failed_steps: set[str] = set()
        self.options: OptionsWindow | None = None  # the options window while it is open
        self._tried: Preferences | None = None  # the look being tried out in the options window
        self._menu_labels: dict[str, str] = {}  # menu item name -> message key of its label
        self._pet: PetWindow | None = None
        self._pet_detail: PetDetail | None = None
        self.frame = WindowFrame(self.prefs, demo=demo)
        try:
            self._assemble(notifier, started_at)
        except BaseException:
            if hasattr(self, "_views"):
                self._views.close()
            self.frame.deleteLater()  # nothing was started yet
            self.deleteLater()
            raise
        # Last, so a window that fails to come up has started nothing; a failed start stops what did start.
        try:
            self._start_sources()
        except BaseException:
            self.close()
            raise

    def _assemble(self, notifier: Any, started_at: float) -> None:
        self.frame.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)  # the monitor is rarely the active window
        self.frame.placed.connect(self._save_placement)
        self.frame.setWindowTitle(text(self.prefs.language, "app.title"))

        toolbar = QWidget()
        toolbar.setObjectName("monitor_toolbar")
        row = QHBoxLayout(toolbar)
        row.setContentsMargins(16, 4, 12, 4)
        row.setSpacing(4)
        icon = QLabel()
        icon.setPixmap(icon_pixmap("ai-cli-monitor"))
        title = ToolbarTitle("AI CLI Monitoring")
        title.setObjectName("app_title")
        self.options_button = self._toolbar_button("options_button", "", self.show_options)
        self.options_button.setIconSize(QSize(16, 14))
        self.options_button.setToolTip(text(self.prefs.language, "options.button"))
        self.refresh_button = self._toolbar_button("refresh_button", "↻", self.refresh_usage)
        close_button = self._toolbar_button("close_button", "✕", self.close_window)
        row.addWidget(icon)
        row.addWidget(title, 1)
        row.addWidget(self.options_button)
        row.addWidget(self.refresh_button)
        row.addWidget(close_button)
        self.frame.add_header(toolbar)
        self.frame.drag_by(toolbar)
        self.attention_button = QPushButton()
        self.attention_button.setObjectName("attention_filter")
        self.attention_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.attention_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.attention_button.clicked.connect(self.toggle_attention)
        self.attention_button.hide()
        self.frame.add_header(self.attention_button)

        self._build_sections()
        self._views = MonitorWindowViews(self.frame, {
            "claude": (self.claude_header, self.usage.claude, self.claude_divider, self.claude_list),
            "antigravity": (self.antigravity_header, self.usage.antigravity, self.antigravity_divider, self.antigravity_list),
            "codex": (self.gpt_header, self.usage.codex, self.gpt_divider, self.gpt_list),
        })
        self._views.placement_changed.connect(self._save_placement)
        self._views.options_requested.connect(self.show_options)
        self._views.refresh_requested.connect(self.refresh_usage)
        self._views.attention_requested.connect(self.toggle_attention)
        self._views.close_requested.connect(self.close_window)
        self._views.menu_requested.connect(self._show_frame_menu)
        self._views.scrolled.connect(self.dots.sync)
        self._make_sources(notifier, started_at)
        self.menu = QMenu(self.frame)
        self._add_menu_item("menu_refresh", "app.refresh", self.refresh_usage)
        self.menu.addSeparator()
        if self.has_tray:
            hide_label = "app.hide_menubar" if sys.platform == "darwin" else "app.hide"
            self._add_menu_item("menu_hide", hide_label, self.hide)
            self._add_menu_item("menu_restart", "app.restart", lambda: self.shutdown(restart=True))
        self._add_menu_item("menu_quit", "app.quit", self.shutdown)
        self.frame.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.frame.customContextMenuRequested.connect(self._show_menu)
        self.frame.close_requested.connect(self.close_window)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self.frame).activated.connect(self.close_window)
        if self.prefs.pet_mode:
            self._enter_pet_mode()
        else:
            self._views.select_mode(self.prefs)
        self._apply_appearance()
        self._usage_stopped.connect(self._finish)
        self._refresh_steps = (self._usage_refresh.poll, self.refresh_claude_usage, self.refresh_usage_display,
                               self.refresh_antigravity, self.refresh_claude, self.refresh_gpt,
                               self.refresh_attention, self.layout_sections, self._refresh_pet)
        self._redraw()
        self._usage_refresh.poll()  # the workers find this first request when they start
        self._refresh_timer = QTimer(self)
        self._refresh_timer.timeout.connect(self.refresh_display)
        self._refresh_timer.start(FIRST_REFRESH_MS)
        self.frame.fit_height()

    def _toolbar_button(self, name: str, label: str, run: Callable[[], None]) -> QPushButton:
        button = QPushButton(label)
        button.setObjectName(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(lambda _checked=False: run())
        return button

    def _look(self) -> Preferences:
        """Where theme, opacity and text size come from: the options window's try-out while there is one."""
        return self._tried or self.prefs

    def _colors(self) -> dict[str, str]:
        return THEMES[self._look().theme]

    def _redraw(self) -> None:
        """Draw every section from what was last read, without reading anything again."""
        for draw in (self.draw_claude_usage, self.refresh_usage_display, self.draw_claude, self.draw_antigravity,
                     self.draw_gpt, self.refresh_attention, self.layout_sections, self._refresh_pet):
            draw()

    def _build_sections(self) -> None:
        """Fill the body: for each service a heading, its usage cards and its session list."""
        colors, body = self._colors, self.frame.body_layout
        self._inbox: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.usage = UsagePanel(colors, self._inbox, demo=self.demo,
                                warning_percent=self.prefs.quota_warning_percent)
        self.dots = SessionDots(colors, self)
        self.frame.scroll.verticalScrollBar().valueChanged.connect(lambda _value: self.dots.sync())

        def header(name: str, title: str, accent_key: str, gap: int) -> SectionHeader:
            return SectionHeader(name, title, accent_key, colors, lambda: self._look().theme in DARK_THEMES, gap=gap)

        def session_list(name: str, toggle_pin: Callable[[str], None], acknowledge: Callable[[SessionRow], None],
                         **options: str) -> SessionList:
            sessions = SessionList(self.dots, colors, **options)
            sessions.setObjectName(name)
            sessions.setContentsMargins(SECTION_SIDE_PADDING, 0, SECTION_SIDE_PADDING, 8)
            sessions.pin_toggled.connect(toggle_pin)
            sessions.acknowledged.connect(acknowledge)
            return sessions

        def divider(name: str) -> QFrame:
            line = QFrame()  # a line under the usage cards, with the gap to the sessions below it
            line.setObjectName(name)
            line.setProperty("role", "divider")
            line.setFixedHeight(6)
            return line

        self.empty_attention = role_label("note")
        self.empty_attention.setObjectName("empty_attention")
        self.empty_attention.setContentsMargins(13, 11, 13, 11)
        self.claude_header = header("claude_header", "Claude", "claude", 6)  # layout_sections sets its gap
        self.claude_header.icon.setPixmap(icon_pixmap("claude"))
        self.claude_header.add_mark(self.usage.stale_mark)
        self.frame.drag_by(self.claude_header)
        self.claude_divider = divider("claude_divider")
        self.claude_list = session_list("claude_sessions", self.toggle_claude_pin, self.acknowledge_claude)
        self.antigravity_header = header("antigravity_header", "Antigravity", "action", 4)
        self.antigravity_header.icon.setPixmap(icon_pixmap("antigravity"))
        self.antigravity_divider = divider("antigravity_divider")
        self.antigravity_list = session_list("antigravity_sessions", self.toggle_antigravity_pin,
                                             self.acknowledge_antigravity)
        self.gpt_header = header("gpt_header", "GPT", "accent", 4)
        for service, section in (("claude", self.claude_header), ("antigravity", self.antigravity_header),
                                 ("codex", self.gpt_header)):
            section.usage_toggle.clicked.connect(
                lambda _checked=False, key=service: self.toggle_usage(key),
            )
        self.gpt_divider = divider("gpt_divider")
        self.gpt_list = session_list("gpt_sessions", self.toggle_gpt_pin, self.acknowledge_gpt,
                                     waiting_label="session.input")
        for service, sessions in (("claude", self.claude_list), ("antigravity", self.antigravity_list),
                                  ("codex", self.gpt_list)):
            sessions.completed_clicked.connect(lambda key=service: self._show_completed_service(key))
        for part in (self.empty_attention, self.claude_header, self.usage.claude, self.claude_divider,
                     self.claude_list, self.antigravity_header, self.usage.antigravity, self.antigravity_divider,
                     self.antigravity_list, self.gpt_header,
                     self.usage.codex, self.gpt_divider, self.gpt_list):
            part.hide()
            body.addWidget(part)

    def _make_sources(self, notifier: Any, started_at: float) -> None:
        """Set up what reads usage and session states, without starting it. The refresh timer shows what they find."""
        gpt_path = codex_status_path()
        self._approval_watch = None
        if os.name == "nt" and not self.demo and self.has_tray:
            from monitor_app.codex_approval import CodexApprovalWatch

            self._approval_watch = CodexApprovalWatch(gpt_path.parent / "cache")
        self._poller = UsagePoller(self._inbox, self.demo, session_path=gpt_path)
        self._claude_poller = None if self.demo else ClaudeUsagePoller()
        self._claude_usage = ClaudeUsageCache(demo=self.demo)
        self._background = ThreadPoolExecutor(max_workers=4, thread_name_prefix="MonitorIO")
        self._antigravity_usage = AntigravityUsageRefresh(
            self._background, enabled=not self.demo and (
                self.prefs.show_antigravity_usage or bool(self.prefs.antigravity_auto_resume_since)
            ),
        )
        self._usage_refresh = UsageRefreshSchedule(
            self._poller, self._claude_poller, self.prefs.refresh_seconds, antigravity=self._antigravity_usage,
        )
        self._sounds = ThreadPoolExecutor(max_workers=1, thread_name_prefix="CompletionSound")
        self._quota_notifications = None if self.demo else QuotaNotifications(
            getattr(notifier, "show_quota_notification", None), self._play_sound,
        )
        self._sound_closing = threading.Event()
        self._completion_acknowledgment = CompletionAcknowledgment(self, started_at, {
            "claude": self.acknowledge_claude,
            "antigravity": self.acknowledge_antigravity,
            "codex": self.acknowledge_gpt,
        }, self._rows_in_view)
        self.sessions = MonitorSessionUpdates(
            demo=self.demo, tray=notifier if os.name == "nt" else None, background=self._background,
            gpt_path=gpt_path, approval_watch=self._approval_watch, gpt_alerts_since=started_at,
            get_preferences=lambda: self.prefs, queue_completion_sound=self._queue_completion_sound,
        )

    def _start_sources(self) -> None:
        if not self.demo:
            self._record_watcher = SessionRecordWatcher(self, self._background, self.sessions.discovery_targets())
        for source in (self._poller, self._claude_poller, self._approval_watch):
            if source is not None:
                source.start()

    def _play_sound(self, key: str, path: str) -> None:
        if os.name == "nt" or sys.platform == "darwin":
            self._sounds.submit(play_alert_sound, key, path, self._sound_closing)

    def _queue_completion_sound(self, provider: str) -> None:
        if self.prefs.notify_sound:
            self._play_sound(provider, self.prefs.sound_files.get(provider, ""))

    def _add_menu_item(self, name: str, label_key: str, run) -> None:
        action = self.menu.addAction(text(self.prefs.language, label_key))
        action.setObjectName(name)
        self._menu_labels[name] = label_key
        action.triggered.connect(lambda _checked=False: run())

    def _show_menu(self, position: QPoint) -> None:
        self._show_frame_menu(self.frame, position)

    def _show_frame_menu(self, frame: WindowFrame, position: QPoint) -> None:
        self.menu.popup(frame.mapToGlobal(position))

    def _save_placement(self, changes: dict) -> None:
        """Keep where the user put the window. The demo saves nothing, so it does not move the real monitor."""
        if self.prefs.compact_mode or self.prefs.pet_mode:
            return
        if self.demo:
            self.prefs = replace(self.prefs, **{
                name: value for name, value in changes.items()
                if name in ("window_height", "split_window_rectangles", "split_window_links")
            })
            return
        updated = replace(self.prefs, **changes)
        if updated == self.prefs:
            return
        try:
            update_preferences(changes)  # only the place: the options may be saving their settings right now
            self.prefs = updated
        except OSError:
            sized = "window_width" in changes or "window_height" in changes
            logging.exception("WINDOW_SIZE_SAVE_ERROR" if sized else "WINDOW_POSITION_SAVE_ERROR")

    def _enter_pet_mode(self) -> None:
        self._views.hide()
        self._views.select_mode(replace(self.prefs, window_mode="integrated", compact_mode=False))
        if self._pet is None:
            self._pet = PetWindow()
            self._pet.placed.connect(self._pet_placed)
            self._pet.detail_requested.connect(self._toggle_pet_detail)
            self._pet.close_requested.connect(self.close_window)
            self._pet_menu = QMenu(self._pet)
            self._pet_options_action = self._pet_menu.addAction(text(self.prefs.language, "options.button"))
            self._pet_options_action.triggered.connect(lambda _checked=False: self.show_options(self._pet))
            self._pet_menu.addActions(self.menu.actions())
            self._pet.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            self._pet.customContextMenuRequested.connect(
                lambda position: self._pet_menu.popup(self._pet.mapToGlobal(position))
            )
            self._pet_detail = PetDetail(self._pet, self._colors)
            self._pet_detail.options_button.clicked.connect(lambda _checked=False: self.show_options(self._pet_detail))
            self._pet_detail.refresh_button.clicked.connect(self.refresh_usage)
            self._pet_detail.scroll.verticalScrollBar().valueChanged.connect(lambda _value: self.dots.sync())
        for service, (_, usage, _, sessions) in self._views.sections.items():
            self.usage.show_compact(service, self.prefs.language, enabled=False)
            self._pet_detail.attach(service, usage, sessions)
        self._refresh_pet()
        x, y = self.frame.layout_geometry()[:2]
        if not self.demo and self.prefs.pet_x is not None and self.prefs.pet_y is not None:
            x, y = self.prefs.pet_x, self.prefs.pet_y
        self._pet.place(x, y)

    def _leave_pet_mode(self) -> None:
        self._pet.hide()
        self._pet_detail.hide()
        for section in self._views.sections.values():
            for widget in section:
                self.frame.body_layout.addWidget(widget)
        self.frame.set_automatic_height(self.prefs.uses_automatic_height, self.prefs.window_height)

    def _refresh_pet(self, *, include_detail: bool = False) -> None:
        if self.prefs.pet_mode and self._pet is not None:
            sessions, prefs = self.sessions, self._look()
            summaries = tuple(service_summary(status.items, prefs.language)
                              for status in (sessions.cl_status, sessions.gpt_status, sessions.ag_status))
            old_geometry = self._pet.geometry()
            self._pet.refresh(summaries, prefs, self._colors())
            panel = self._pet_detail
            if include_detail or panel.isVisible():
                panel.refresh(prefs, summaries, self.usage)
                if panel.isVisible() and self._pet.geometry() != old_geometry:
                    panel.reposition()

    def _pet_placed(self, changes: dict) -> None:
        if not self.demo:
            try:
                update_preferences(changes)
            except OSError:
                logging.exception("PET_POSITION_SAVE_ERROR")
        self.prefs = replace(self.prefs, **changes)
        if self._pet_detail.isVisible():
            self._pet_detail.reposition()

    def _toggle_pet_detail(self) -> None:
        panel = self._pet_detail
        if panel.isVisible():
            panel.hide()
            return
        self._redraw()
        # Fit the populated panel before exposing it on the desktop.
        self._refresh_pet(include_detail=True)
        panel.reposition()
        panel.show()
        panel.raise_()
        panel.activateWindow()
        self.dots.sync()

    def _apply_appearance(self) -> None:
        look = self._look()
        style = stylesheet(self._colors(), look.text_scale)
        icon = options_icon(self._colors()["action"])
        self.frame.setWindowOpacity(look.opacity / 100)
        self.frame.setStyleSheet(style)
        self.gpt_header.icon.setPixmap(icon_pixmap("gpt-dark" if look.theme in DARK_THEMES else "gpt-light"))
        self.options_button.setIcon(icon)
        self._views.set_appearance(look, style, icon)
        self._views.set_refresh_hint(self.refresh_button.toolTip())
        if self._pet_detail is not None:
            self._pet_detail.options_button.setIcon(icon)
            self._pet_detail.refresh_button.setToolTip(self.refresh_button.toolTip())

    # The options window tries a look out on this window, and saves or drops it.

    def show_options(self, anchor: WindowFrame | PetWindow | PetDetail | None = None) -> None:
        if self.closing:
            return
        if self.options is None:
            frame = anchor or next((part for part in self._views.active_frames() if part.isVisible()),
                                    self._pet if self.prefs.pet_mode else self.frame)
            self.options = OptionsWindow(lambda: self.prefs, demo=self.demo, background=self._background,
                                         work_area=frame.work_area, parent=frame)
            self.options.previewed.connect(self._try_look)
            self.options.saved.connect(self.apply_preferences)
            self.options.sound_preview.connect(self._play_sound)
            self.options.finished.connect(self._options_closed)
        self.options.show()
        self.options.raise_()
        self.options.activateWindow()

    def _try_look(self, tried: Preferences) -> None:
        self._tried = tried
        self._apply_appearance()
        self._redraw()

    def _options_closed(self, _result: int) -> None:
        """Saved or cancelled: either way the window shows what the preferences say."""
        self.options.deleteLater()
        self.options = None
        self._tried = None
        self._apply_appearance()
        self._redraw()

    def apply_preferences(self, updated: Preferences) -> None:
        """Take the preferences the options window saved."""
        if self.closing:
            return
        # The window may have been moved or a session pinned while the options were being saved.
        height_mode_changed = updated.uses_automatic_height != self.prefs.uses_automatic_height
        placement = {name: getattr(self.prefs, name) for name in WINDOW_OWNED}
        if height_mode_changed and not updated.uses_automatic_height:
            placement["window_height"] = updated.window_height
        updated = replace(updated, **placement)
        previous, self.prefs = self.prefs, updated
        self.usage.warning_percent = updated.quota_warning_percent
        pet_changed = updated.pet_mode != previous.pet_mode
        mode_changed = pet_changed or (updated.window_mode, updated.compact_mode) != (
            previous.window_mode, previous.compact_mode
        )
        was_shown = self._views.visible() or (self._pet is not None and self._pet.isVisible())
        if pet_changed:
            if updated.pet_mode:
                self._enter_pet_mode()
            else:
                self._leave_pet_mode()
        if mode_changed and not updated.pet_mode:
            source = self.options.parentWidget() if self.options is not None else None
            self._views.select_mode(updated, anchor=source if isinstance(source, WindowFrame) else None)
        if height_mode_changed and not updated.pet_mode:
            self.frame.set_automatic_height(updated.compact_mode or updated.uses_automatic_height, updated.window_height)
            self._views.update_height_mode(updated)
        paging = ("session_paging", "claude_page_size", "antigravity_page_size", "gpt_page_size")
        if any(getattr(previous, name) != getattr(updated, name) for name in paging):
            self._views.reset_scroll()
            for sessions in (self.claude_list, self.antigravity_list, self.gpt_list):
                sessions.reset_page()
        ag_usage_needed = updated.show_antigravity_usage or bool(updated.antigravity_auto_resume_since)
        if not self.demo and (ag_usage_needed != self._antigravity_usage.enabled
                              or updated.antigravity_auto_resume_since != previous.antigravity_auto_resume_since):
            self._antigravity_usage.enabled = ag_usage_needed
            self._antigravity_usage.refresh()
        if updated.refresh_seconds != previous.refresh_seconds:
            self._usage_refresh.set_refresh_seconds(updated.refresh_seconds)
        if updated.language != previous.language:
            self.frame.setWindowTitle(text(updated.language, "app.title"))
            self.options_button.setToolTip(text(updated.language, "options.button"))
            if self._pet is not None:
                self._pet_options_action.setText(text(updated.language, "options.button"))
            for action in self.menu.actions():
                if action.objectName() in self._menu_labels:
                    action.setText(text(updated.language, self._menu_labels[action.objectName()]))
            self.language_changed.emit(updated.language)
        if mode_changed or updated.language != previous.language:
            self._apply_appearance()
        if mode_changed or updated.quota_warning_percent != previous.quota_warning_percent:
            self._redraw()
        self._refresh_pet()
        if pet_changed and was_shown:
            if updated.pet_mode:
                self._pet.show()
            else:
                self._views.show()

    # Each step of the one-second refresh reads its source and redraws, so the ages shown stay current.

    def refresh_display(self) -> None:
        self._refresh_timer.setInterval(REFRESH_MS)
        for step in self._refresh_steps:
            name = step.__name__
            try:
                step()
            except Exception:
                if name not in self._failed_steps:  # one report until the step works again, not one a second
                    logging.exception("DISPLAY_REFRESH_ERROR step=%s", name)
                    self._failed_steps.add(name)
            else:
                self._failed_steps.discard(name)
        self.status_refreshed.emit(self.prefs, self.sessions.cl_status, self.sessions.gpt_status, self.sessions.ag_status)

    def refresh_usage(self) -> None:
        """Ask the usage sources for fresh numbers now."""
        if not self.closing:  # the menu bar still answers while the usage worker is ending
            self._usage_refresh.refresh()

    def refresh_usage_display(self) -> None:
        language = self.prefs.language
        self.usage.read_updates()
        self.usage.show_codex(language)
        source = self._antigravity_usage
        source.poll()
        self.sessions.observe_antigravity_quota(source.quotas if not source.failed else [], source.updated_at)
        self.usage.show_antigravity(
            source.quotas, language, loading=source.loading, failed=source.failed,
            updated_at=source.updated_at if self.prefs.show_antigravity_usage else 0.0,
        )
        codex_quotas = self.usage.current[1] if self.usage.current else []
        self.sessions.observe_codex_quota(codex_quotas if not self.usage.last_error else [],
                                         self.usage.codex_updated_at)
        confirmed_resets = []
        if self._quota_notifications is not None:
            confirmed_resets = self._quota_notifications.update(
                self.prefs, claude=self._claude_usage.data,
                codex=codex_quotas, codex_at=self.usage.codex_updated_at,
                antigravity=source.quotas, antigravity_at=source.updated_at,
            )
        self.usage_refreshed.emit(self._claude_usage.data, codex_quotas, source.quotas, confirmed_resets)
        shown, message = self.refresh_button.toolTip(), self.usage.last_refresh_message(language)
        if message != shown:
            self.refresh_button.setToolTip(message)
            self._views.set_refresh_hint(message)
            if self._pet_detail is not None:
                self._pet_detail.refresh_button.setToolTip(message)
            if QToolTip.isVisible() and QToolTip.text() == shown:  # Qt leaves a tip that is on screen as it was
                QToolTip.showText(QCursor.pos(), message, self.refresh_button)

    def draw_claude_usage(self) -> None:
        visible = not self._attention_only and self.prefs.show_claude_usage
        self.usage.show_claude(self._claude_usage.data, self.prefs.language, visible=visible)

    def refresh_claude_usage(self) -> None:
        self._claude_usage.poll(self._background)
        self.draw_claude_usage()

    def _draw_sessions(self, sessions: SessionList, shown: bool, badge: tuple[str, str, str],
                       items: tuple[SessionRow, ...], page_size: int) -> None:
        if (self._attention_only and not self.prefs.pet_mode) or not shown:
            return
        if self.prefs.compact_mode and not self.prefs.pet_mode:
            summary = compact_session_badge(items, self._colors(), self.prefs.language)
            sessions.render(*summary, (), language=self.prefs.language, page_size=None)
            return
        sessions.render(*badge, items, language=self.prefs.language, keep_folder_context=True,
                        page_size=page_size if self.prefs.session_paging else None)

    def draw_claude(self) -> None:
        status = self.sessions.cl_status
        badge = cl_badge_appearance(status, self._colors(), self.prefs.language)
        self._draw_sessions(self.claude_list, self.prefs.show_claude_sessions, badge, status.items,
                            self.prefs.claude_page_size)

    def refresh_claude(self) -> None:
        self.sessions.poll_claude()
        self.draw_claude()
        self._completion_acknowledgment.observe("claude")

    def draw_antigravity(self) -> None:
        status = self.sessions.ag_status
        badge = ag_badge_appearance(status, self._colors(), self.prefs.language)
        self._draw_sessions(self.antigravity_list, self.prefs.show_antigravity_sessions, badge, status.items,
                            self.prefs.antigravity_page_size)

    def refresh_antigravity(self) -> None:
        self.sessions.poll_antigravity()
        self.draw_antigravity()
        self._completion_acknowledgment.observe("antigravity")

    def draw_gpt(self) -> None:
        badge = ("idle", text(self.prefs.language, "session.idle"), self._colors()["muted"])
        self._draw_sessions(self.gpt_list, self.prefs.show_gpt_sessions, badge, self.sessions.gpt_status.items,
                            self.prefs.gpt_page_size)

    def refresh_gpt(self) -> None:
        self.sessions.poll_gpt()
        self.draw_gpt()
        self._completion_acknowledgment.observe("codex")

    def _rows_in_view(self, provider: str) -> tuple[SessionRow, ...]:
        """What the user can see now of one service's list. A hidden or minimized window shows nothing."""
        frame = self._pet_detail if self.prefs.pet_mode else self._views.frame_for(provider)
        if not frame.isVisible() or frame.isMinimized():
            return ()
        sessions = {"claude": self.claude_list, "antigravity": self.antigravity_list, "codex": self.gpt_list}[provider]
        return sessions.rows_in_view()

    def refresh_attention(self) -> None:
        """Count the sessions waiting for the user; while the filter is on, show only those."""
        language, count = self.prefs.language, 0
        for sessions, status in ((self.claude_list, self.sessions.cl_status),
                                 (self.antigravity_list, self.sessions.ag_status),
                                 (self.gpt_list, self.sessions.gpt_status)):
            rows = attention_rows(status.items)
            count += len(rows)
            if self._attention_only and not self.prefs.pet_mode:
                sessions.render("idle", "", self._colors()["muted"], rows, language=language, page_size=None)
        label = text(language, "session.all_sessions") if self._attention_only else text(
            language, "session.attention_filter", count=count)
        self.attention_button.setText(label)
        set_look(self.attention_button, "filtering", "true" if self._attention_only else "false")
        show = self._attention_only or count > 0
        self.attention_button.setVisible(show)
        self._views.set_attention(label, show, self._attention_only)
        self.empty_attention.setText(text(language, "session.no_attention"))

    def toggle_attention(self) -> None:
        self._attention_only = not self._attention_only
        self._views.reset_scroll()
        for draw in (self.draw_claude_usage, self.draw_claude, self.draw_antigravity, self.draw_gpt,
                     self.refresh_attention, self.layout_sections):
            draw()

    def toggle_usage(self, service: str) -> None:
        """Toggle the usage cards without changing which sessions are visible."""
        collapsed = self.prefs.collapsed_usage
        updated = tuple(key for key in collapsed if key != service) if service in collapsed else (*collapsed, service)
        if not self.demo:
            try:
                update_preferences({"collapsed_usage": updated})
            except OSError:
                logging.warning("USAGE_COLLAPSE_SAVE_ERROR", exc_info=True)
        self.prefs = replace(self.prefs, collapsed_usage=updated)
        self.layout_sections()

    def layout_sections(self) -> None:
        """Show the parts the settings ask for; with the filter on, only the services that have a waiting session."""
        prefs, filtering = self.prefs, self._attention_only
        if prefs.pet_mode:
            self.dots.sync()
            return
        compact = prefs.compact_mode
        waiting = {sessions: filtering and bool(sessions.visible_rows)
                   for sessions in (self.claude_list, self.antigravity_list, self.gpt_list)}
        claude_usage = not filtering and prefs.show_claude_usage
        claude_sessions = waiting[self.claude_list] or not filtering and prefs.show_claude_sessions
        ag_usage = not filtering and prefs.show_antigravity_usage
        ag_sessions = waiting[self.antigravity_list] or not filtering and prefs.show_antigravity_sessions
        gpt_usage = not filtering and prefs.show_gpt_usage
        gpt_sessions = waiting[self.gpt_list] or not filtering and prefs.show_gpt_sessions
        for service, header, enabled in (
            ("claude", self.claude_header, claude_usage),
            ("antigravity", self.antigravity_header, ag_usage),
            ("codex", self.gpt_header, gpt_usage),
        ):
            collapsed = not compact and service in prefs.collapsed_usage
            summary, detail = self.usage.compact_usage(service, prefs.language) if enabled and collapsed else ("", "")
            header.show_usage_control(enabled=enabled, collapsed=collapsed, summary=summary,
                                      detail=detail, language=prefs.language, compact=compact)
            self.usage.show_compact(service, prefs.language, enabled=enabled and compact)
        claude_body = claude_usage and (compact or "claude" not in prefs.collapsed_usage)
        ag_body = ag_usage and (compact or "antigravity" not in prefs.collapsed_usage)
        gpt_body = gpt_usage and (compact or "codex" not in prefs.collapsed_usage)
        for part, shown in (
            (self.empty_attention, filtering and not any(waiting.values())),
            (self.claude_header, claude_usage or claude_sessions),
            (self.usage.claude, claude_body),
            (self.claude_divider, claude_body and claude_sessions),
            (self.claude_list, claude_sessions),
            (self.antigravity_header, ag_usage or ag_sessions),
            (self.usage.antigravity, ag_body),
            (self.antigravity_divider, ag_body and ag_sessions),
            (self.antigravity_list, ag_sessions),
            (self.gpt_header, gpt_usage or gpt_sessions),
            (self.usage.codex, gpt_body),
            (self.gpt_divider, gpt_body and gpt_sessions),
            (self.gpt_list, gpt_sessions),
        ):
            part.setVisible(shown)
        self.claude_header.set_gap(4 if filtering else 6)  # the usage cards under it sit a little lower
        waiting_services = {service for service, sessions in (
            ("claude", self.claude_list), ("antigravity", self.antigravity_list), ("codex", self.gpt_list),
        ) if waiting[sessions]}
        self._views.layout(prefs, filtering=filtering, waiting_services=waiting_services)
        self.dots.sync()  # sections and lines came or went, so other dots may be in view now

    def _toggle_pin(self, session_id: str, toggle: Callable[[str], Preferences | None],
                    draw: Callable[[], None], *, first_page_of: SessionList | None = None) -> None:
        updated = toggle(session_id)  # None when the pin could not be saved
        if updated is not None:
            self.prefs = updated
            if first_page_of is not None and not self._attention_only:
                first_page_of.reset_page()
            draw()

    def toggle_claude_pin(self, session_id: str) -> None:
        self._toggle_pin(session_id, self.sessions.toggle_pin, self.draw_claude)

    def toggle_antigravity_pin(self, session_id: str) -> None:
        self._toggle_pin(session_id, self.sessions.toggle_ag_pin, self.draw_antigravity)

    def toggle_gpt_pin(self, session_id: str) -> None:
        # A pinned Codex session moves to the top of the list, so the list turns back to its first page.
        self._toggle_pin(session_id, self.sessions.toggle_gpt_pin, self.draw_gpt, first_page_of=self.gpt_list)

    def _show_completed_service(self, service: str) -> None:
        """Bring the running service window forward after a completion is selected."""
        if self.demo or self.closing:
            return
        # A monitor click confirms one row. Its resulting focus event should not confirm older siblings.
        self._completion_focus = service, time.time()
        if not activate_service(service):
            self._completion_focus = None
            QToolTip.showText(QCursor.pos(), text(self.prefs.language, "session.app_unavailable"),
                              self._pet_detail if self.prefs.pet_mode else self._views.frame_for(service))

    def acknowledge_claude(self, row: SessionRow) -> bool:
        """True once the completion is saved as seen."""
        if not self.sessions.acknowledge_claude(row):
            return False
        self.draw_claude()
        return True

    def acknowledge_antigravity(self, row: SessionRow) -> bool:
        if not self.sessions.acknowledge_antigravity(row):
            return False
        self.draw_antigravity()
        return True

    def acknowledge_gpt(self, row: SessionRow) -> bool:
        saved = self.sessions.acknowledge_gpt(row)
        self.draw_gpt()
        return bool(saved)

    @Slot()
    def show(self) -> None:
        if self.closing:
            return
        logging.info("WINDOW_SHOW")
        if self.prefs.pet_mode:
            self._pet.show()
            self._pet.raise_()
        else:
            self._views.show().activateWindow()
        if self.options is not None:
            self.options.show()  # it left with the windows
            self.options.raise_()
        self.keep_on_top()

    @Slot()
    def show_if_hidden(self) -> None:
        """macOS: a click on the Dock icon turns to the app; a hidden window comes back with it."""
        visible = self._pet.isVisible() if self.prefs.pet_mode else self._views.visible()
        if not self.closing and not visible:
            self.show()

    @Slot()
    def hide(self) -> None:
        if self.closing:
            return
        self._hide_windows()
        logging.info("WINDOW_HIDE_TO_TRAY")

    def _hide_windows(self) -> None:
        if self._pet is not None:
            self._pet.hide()
            self._pet_detail.hide()
        self._views.hide()
        if self.options is not None:
            self.options.hide()  # open still: it comes back with the window

    @Slot()
    def close_window(self) -> None:
        """The close button, Escape and the system's close request hide the window while a tray icon can bring it back."""
        if self.closing:
            return
        if self.prefs.pet_mode and self._pet_detail.isVisible():
            self._pet_detail.hide()
        elif self.has_tray:
            self.hide()
        else:
            self.shutdown()

    @Slot()
    def keep_on_top(self) -> None:
        """Windows lets other windows cover an always-on-top one; put the monitor back above them."""
        if os.name == "nt" and not self.closing:
            from monitor_app.os_integration.windows_topmost import restore_topmost

            frames = self._views.active_frames()
            if self._pet is not None and self._pet.isVisible():
                frames = (*frames, self._pet, self._pet_detail)
            for frame in frames:
                if frame.isVisible():
                    restore_topmost(int(frame.winId()))
            if self.options is not None and self.options.isVisible():
                restore_topmost(int(self.options.winId()))

    def watch_completion_focus(self, current_service: Callable[[], str | None]) -> None:
        self._completion_acknowledgment.watch(current_service)
        self.sessions.watch_completion_focus(current_service)

    @Slot(object)
    def service_focused(self, focus: ServiceFocus) -> None:
        """Confirm older completions when the user enters a different AI app."""
        if self.closing:
            return
        entered = self._completion_acknowledgment.focus_changed(focus.provider)
        if focus.provider == "codex" and self._approval_watch is not None:
            self._approval_watch.refresh_windows()
        if focus.provider is None:
            return
        visit, self._completion_focus = self._completion_focus, None
        from_completion = visit is not None and focus.provider == visit[0] and 0 <= focus.through - visit[1] <= 1.0
        if entered and not from_completion:
            self.sessions.acknowledge_focused_service(focus.provider, focus.through)

    @Slot(str)
    def handle_command(self, command: str) -> None:
        """Carry out a choice from the tray menu."""
        if command == "show":
            self.show()
        elif command == "hide":
            self.hide()
        elif command == "refresh":
            self.refresh_usage()
        elif command == "restart":
            self.shutdown(restart=True)
        elif command == "quit":
            self.shutdown()

    @Slot()
    def shutdown(self, restart: bool = False) -> None:
        """Hide the window and end the Codex usage worker; finished follows once the worker has ended."""
        if self.closing:
            return
        self._hide_windows()
        self.closing = True
        self._leave_options()
        self._refresh_timer.stop()
        self.closing_started.emit()
        self._completion_acknowledgment.stop()
        self._antigravity_usage.close()
        self._result = "restart" if restart else "quit"
        logging.info("SHUTDOWN_REQUEST reason=%s", self._result)
        # The worker may be in the middle of connecting; waiting for it here would freeze the screen.
        self._stopping = threading.Thread(target=self._stop_usage_worker, name="UsageShutdown", daemon=True)
        self._stopping.start()

    def _leave_options(self) -> None:
        if self.options is not None and self._last_save is None:
            self._last_save = self.options.abandon()

    def _stop_usage_worker(self) -> None:
        try:
            self._poller.close()
            self._antigravity_usage.close(wait=True)
            # A connection may still be starting when close is asked for; its worker ends before a restart begins.
            if self._poller.thread.is_alive():
                self._poller.thread.join()
            if self._last_save is not None:  # a restart must find the options the user just applied
                try:
                    failure = self._last_save.exception()
                except CancelledError:
                    failure = None
                if failure is not None:
                    logging.error("OPTIONS_SAVE_ERROR", exc_info=failure)
        except Exception:
            self._result = "quit"
            logging.exception("Usage worker shutdown failed")
        finally:
            self._usage_stopped.emit()

    @Slot()
    def _finish(self) -> None:
        self.finished.emit(self._result)

    def close(self) -> None:
        """Stop what the window started and release it. Requests still queued for it are dropped with it."""
        self.closing = True
        self._leave_options()
        self._refresh_timer.stop()
        self._completion_acknowledgment.stop()
        self._sound_closing.set()
        self._sounds.shutdown(wait=False, cancel_futures=True)
        if self._record_watcher is not None:
            self._record_watcher.close()
        self._antigravity_usage.close()
        self.sessions.close()
        self._background.shutdown(wait=False, cancel_futures=True)
        for source in (self._approval_watch, self._claude_poller):
            try:
                if source is not None:
                    source.close()
            except Exception:  # the rest still has to stop, and a restart that was asked for still has to follow
                logging.exception("SOURCE_CLOSE_ERROR source=%s", type(source).__name__)
        if self._stopping is None:
            # The loop ended without a shutdown request; the usage worker still has to end.
            self._stopping = threading.Thread(target=self._stop_usage_worker, name="UsageShutdown", daemon=True)
            self._stopping.start()
        self._stopping.join()
        if self._pet is not None:
            self._pet.hide()
            self._pet.deleteLater()
            self._pet_detail.hide()
            self._pet_detail.deleteLater()
        self._views.close()
        self.frame.deleteLater()
        self.deleteLater()
