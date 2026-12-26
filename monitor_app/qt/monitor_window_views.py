"""Host the shared service widgets in one frame or in three independently placed windows."""
from __future__ import annotations

from dataclasses import replace
from functools import partial

from PySide6.QtCore import QPoint, QSize, Qt, Signal, QObject
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from monitor_app.monitor_i18n import text
from monitor_app.monitor_preferences import MIN_WINDOW_HEIGHT, MIN_WINDOW_WIDTH, Preferences
from monitor_app.qt.section_header import icon_pixmap
from monitor_app.qt.theme import role_label, set_look
from monitor_app.qt.window_dock_controller import WindowDockController
from monitor_app.qt.window_frame import WindowFrame
from monitor_app.window_docking import SERVICE_IDS, Rect

_SERVICE_TITLES = {"claude": "Claude", "antigravity": "Antigravity", "codex": "GPT"}


class MonitorWindowViews(QObject):
    placement_changed = Signal(dict)
    options_requested = Signal(object)
    refresh_requested = Signal()
    attention_requested = Signal()
    close_requested = Signal()
    menu_requested = Signal(object, QPoint)
    scrolled = Signal()

    def __init__(self, integrated: WindowFrame, sections: dict[str, tuple[QWidget, ...]]) -> None:
        super().__init__()
        self.integrated, self.sections = integrated, sections
        self.frames: dict[str, WindowFrame] = {}
        self._options: dict[str, QPushButton] = {}
        self._refresh: dict[str, QPushButton] = {}
        self._detach: dict[str, QPushButton] = {}
        self._attention: dict[str, QPushButton] = {}
        self._empty: dict[str, QLabel] = {}
        self._dock: WindowDockController | None = None
        self._split = False
        self._enabled = set(SERVICE_IDS)

    @property
    def split(self) -> bool:
        return self._split

    def active_frames(self) -> tuple[WindowFrame, ...]:
        return tuple(self.frames.values()) if self._split else (self.integrated,)

    def frame_for(self, service: str) -> WindowFrame:
        return self.frames[service] if self._split else self.integrated

    def visible(self) -> bool:
        return any(frame.isVisible() for frame in self.active_frames())

    def select_mode(self, prefs: Preferences, *, anchor: WindowFrame | None = None) -> None:
        compact_anchor = self._compact_anchor(prefs, anchor) if prefs.compact_mode else None
        self.integrated.set_compact_layout(prefs, anchor=compact_anchor)
        split = prefs.window_mode == "split" and not prefs.compact_mode
        if split == self._split:
            return
        shown = self.visible()
        self.hide()
        self._split = split
        first_split = split and not self.frames
        if first_split:
            self._create_frames(prefs)
        if self._dock is not None:
            self._dock.set_active(split)
        for service, widgets in self.sections.items():
            layout = self.frame_for(service).body_layout
            for widget in widgets:
                hidden = widget.isHidden()
                layout.addWidget(widget)
                widget.setVisible(not hidden)
            if split:
                layout.removeWidget(self._empty[service])
                layout.addWidget(self._empty[service])
        if split:
            self._configure_services(prefs)
            self.fit()
            self._dock.restore()
            if first_split and len(prefs.split_window_rectangles) < len(SERVICE_IDS):
                self._dock.save_placement()
        if shown:
            self.show()

    def _compact_anchor(self, prefs: Preferences, anchor: WindowFrame | None) -> Rect | None:
        if self._split:
            active = self.active_frames()
            if anchor in active:
                return anchor.layout_geometry()
            if visible := next((frame for frame in active if frame.isVisible()), None):
                return visible.layout_geometry()
        if prefs.window_mode == "split" and not self.integrated.isVisible():
            enabled = self._enabled_services(prefs) or {SERVICE_IDS[0]}
            return next((prefs.split_window_rectangles[service] for service in SERVICE_IDS
                         if service in enabled and service in prefs.split_window_rectangles), None)
        return None

    def update_height_mode(self, prefs: Preferences) -> None:
        for service, frame in self.frames.items():
            stored = prefs.split_window_rectangles.get(service)
            height = max(MIN_WINDOW_HEIGHT, stored[3]) if stored else None
            frame.set_automatic_height(prefs.uses_automatic_height, height)
        if self._split:
            self._dock.restore()

    def _initial_rectangles(self, prefs: Preferences) -> dict[str, Rect]:
        left, top, right, bottom = self.integrated.work_area()
        width = min(max(MIN_WINDOW_WIDTH, prefs.window_width), max(MIN_WINDOW_WIDTH, right - left))
        step = width + 24
        columns = min(len(SERVICE_IDS), max(1, (right - left + 24) // step))
        base_x = max(left, min(self.integrated.x(), right - columns * step + 24))
        row_count = (len(SERVICE_IDS) + columns - 1) // columns
        spacing = max(42, (bottom - top) // row_count)
        base_y = max(top, min(self.integrated.y(), bottom - (row_count - 1) * spacing - 64))
        default_height = prefs.window_height or MIN_WINDOW_HEIGHT
        return {
            service: prefs.split_window_rectangles.get(
                service, (base_x + index % columns * step, base_y + index // columns * spacing, width, default_height),
            )
            for index, service in enumerate(SERVICE_IDS)
        }

    @staticmethod
    def _button(name: str, caption: str) -> QPushButton:
        button = QPushButton(caption)
        button.setObjectName(name)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def _create_frames(self, prefs: Preferences) -> None:
        for service, (x, y, width, height) in self._initial_rectangles(prefs).items():
            geometry = replace(prefs, window_x=x, window_y=y, window_width=width,
                               window_height=max(height, MIN_WINDOW_HEIGHT),
                               window_auto_height=prefs.uses_automatic_height)
            frame = WindowFrame(geometry, demo=False)
            frame.setProperty("service", service)
            frame.setWindowTitle(f"{text(prefs.language, 'app.title')} · {_SERVICE_TITLES[service]}")
            frame.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)
            frame.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            frame.customContextMenuRequested.connect(partial(self.menu_requested.emit, frame))
            frame.close_requested.connect(self.close_requested)
            QShortcut(QKeySequence(Qt.Key.Key_Escape), frame).activated.connect(self.close_requested)
            frame.scroll.verticalScrollBar().valueChanged.connect(self._scroll_changed)
            self.frames[service] = frame
            self._build_toolbar(service, frame)
            note = self._empty[service] = role_label("note")
            note.setContentsMargins(13, 11, 13, 11)
            note.hide()

        self._dock = WindowDockController(self.frames, prefs.split_window_links, self.placement_changed.emit, parent=self)
        self._dock.links_changed.connect(self._show_connections)
        for service, button in self._detach.items():
            button.clicked.connect(partial(self.detach, service))
        self._show_connections()

    def _build_toolbar(self, service: str, frame: WindowFrame) -> None:
        toolbar = QWidget()
        toolbar.setObjectName("monitor_toolbar")
        row = QHBoxLayout(toolbar)
        row.setContentsMargins(10, 3, 8, 3)
        row.setSpacing(4)
        icon = QLabel()
        icon.setPixmap(icon_pixmap("ai-cli-monitor"))
        row.addWidget(icon)
        row.addStretch()
        attention = self._attention[service] = self._button("attention_filter", "")
        self._options[service] = self._button("options_button", "")
        self._options[service].setIconSize(QSize(16, 14))
        refresh = self._refresh[service] = self._button("refresh_button", "↻")
        detach = self._detach[service] = self._button("detach_button", "⤢")
        close = self._button("close_button", "✕")
        for button in (self._options[service], refresh, detach, close):
            button.setFixedWidth(27)
        for button in (attention, self._options[service], refresh, detach, close):
            row.addWidget(button)
        self._options[service].clicked.connect(lambda _checked=False: self.options_requested.emit(frame))
        refresh.clicked.connect(self.refresh_requested)
        attention.clicked.connect(self.attention_requested)
        close.clicked.connect(self.close_requested)
        attention.hide()
        frame.add_header(toolbar)
        frame.drag_by(toolbar)

    def _scroll_changed(self, _value: int) -> None:
        self.scrolled.emit()

    def detach(self, service: str) -> None:
        if self._dock is not None:
            self._dock.detach(service)

    def _show_connections(self) -> None:
        for service, button in self._detach.items():
            button.setVisible(self._dock.linked(service))

    def set_appearance(self, prefs: Preferences, style: str, options_icon: QIcon) -> None:
        for service, frame in self.frames.items():
            frame.setWindowOpacity(prefs.opacity / 100)
            frame.setStyleSheet(style)
            frame.setWindowTitle(f"{text(prefs.language, 'app.title')} · {_SERVICE_TITLES[service]}")
            self._options[service].setIcon(options_icon)
            self._options[service].setToolTip(text(prefs.language, "options.button"))
            self._detach[service].setToolTip(text(prefs.language, "app.detach_window"))
            self._detach[service].setAccessibleName(text(prefs.language, "app.detach_window"))

    def set_refresh_hint(self, hint: str) -> None:
        for button in self._refresh.values():
            button.setToolTip(hint)

    def set_attention(self, label: str, show: bool, filtering: bool) -> None:
        for button in self._attention.values():
            button.setText(label)
            set_look(button, "filtering", "true" if filtering else "false")
            button.setVisible(show)

    def layout(self, prefs: Preferences, *, filtering: bool, waiting_services: set[str]) -> None:
        if self._split:
            self._configure_services(prefs)
            for service in self._enabled:
                self.sections[service][0].show()
                note = self._empty[service]
                note.setText(text(prefs.language, "session.no_attention"))
                note.setVisible(filtering and service not in waiting_services)
        self.fit()

    @staticmethod
    def _enabled_services(prefs: Preferences) -> set[str]:
        return {
            service for service, enabled in (
                ("claude", prefs.show_claude_usage or prefs.show_claude_sessions),
                ("antigravity", prefs.show_antigravity_usage or prefs.show_antigravity_sessions),
                ("codex", prefs.show_gpt_usage or prefs.show_gpt_sessions),
            ) if enabled
        }

    def _configure_services(self, prefs: Preferences) -> None:
        shown = self.visible()
        self._enabled = self._enabled_services(prefs)
        if shown:
            for service, frame in self.frames.items():
                frame.setVisible(service in (self._enabled or {SERVICE_IDS[0]}))

    def fit(self) -> None:
        for frame in self.active_frames():
            if frame.body_layout.activate():
                frame.fit_height()

    def reset_scroll(self) -> None:
        for frame in self.active_frames():
            frame.scroll.verticalScrollBar().setValue(0)

    def show(self) -> WindowFrame:
        active = self.active_frames()
        for frame in active:
            service = frame.property("service")
            if not self._split or service in (self._enabled or {SERVICE_IDS[0]}):
                frame.show()
                frame.raise_()
        return next((frame for frame in active if frame.isVisible()), self.integrated)

    def hide(self) -> None:
        for frame in self.active_frames():
            frame.hide()

    def close(self) -> None:
        if self._dock is not None:
            self._dock.set_active(False)
        for frame in self.frames.values():
            frame.deleteLater()
