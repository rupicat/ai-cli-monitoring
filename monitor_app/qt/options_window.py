"""Show the options window, try its display settings out on the monitor and save what the user applies."""
from __future__ import annotations

import time

import logging
import os
import subprocess
import wave
from collections.abc import Callable
from concurrent.futures import CancelledError, Executor, Future
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QKeyEvent, QPainter, QPaintEvent, QPalette, QPen, QValidator
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLayout, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox, QStyleFactory, QTabWidget, QVBoxLayout,
    QWidget,
)

from monitor_app import startup_shortcut
from monitor_app.app_storage import resource_directory
from monitor_app.completion_sound import SOUND_KINDS, SOUND_PROVIDERS, sound_key, wav_duration
from monitor_app.display_options import save_display_options
from monitor_app.monitor_i18n import LANGUAGE_NAMES, error_text, text
from monitor_app.monitor_preferences import (
    MAX_REFRESH_SECONDS, MIN_OPACITY, MIN_REFRESH_SECONDS, MIN_WINDOW_HEIGHT, TEXT_SCALES, THEMES, Preferences,
)
from monitor_app.os_integration.windows_caption import paint_caption
from monitor_app.quota_alerts import MAX_QUOTA_WARNING_PERCENT
from monitor_app.qt.integration_tab import IntegrationTab
from monitor_app.qt.pet_options import PetOptions
from monitor_app.qt.theme import options_palette, options_stylesheet
from monitor_app.window_geometry import popup_position

POPUP_WIDTH = 376  # wide enough for the English tab names
OPACITY_STEP = 5  # the slider moves the opacity by this many percent
SHORTEST_PAGE = 96  # a tab too tall for the display scrolls; this much of it always shows
BLANK_SECONDS = -1  # the value of the refresh interval field with nothing typed in it
PAGE_SIZES = (("Claude", "claude_page_size"), ("Antigravity", "antigravity_page_size"), ("GPT", "gpt_page_size"))
SECTIONS = (
    ("Claude", (("show_claude_usage", "show_usage"), ("show_claude_sessions", "show_sessions"))),
    ("Antigravity", (("show_antigravity_usage", "show_usage"), ("show_antigravity_sessions", "show_sessions"))),
    ("GPT", (("show_gpt_usage", "show_usage"), ("show_gpt_sessions", "show_sessions"))),
)
WorkArea = tuple[int, int, int, int]  # left, top, right, bottom


class Picker(QComboBox):
    """A choice from a list, drawn flat in the theme's colors with a small arrow of its own."""

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)  # the stylesheet's flat box has no arrow
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Text), 1.4, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap))
        middle, right = self.height() / 2, self.width() - 9
        painter.drawPolyline([QPointF(right - 4, middle - 2), QPointF(right, middle + 2), QPointF(right + 4, middle - 2)])


class RefreshSeconds(QSpinBox):
    """The usage refresh interval. What was typed stays as typed, an emptied field too, so Apply can say why it will not do."""

    def __init__(self, seconds: int) -> None:
        super().__init__()
        self.setRange(BLANK_SECONDS, 99999)
        self.setSingleStep(30)
        self.setValue(seconds)

    def validate(self, typed: str, position: int) -> object:
        if not typed.strip():
            return QValidator.State.Acceptable, typed, position  # else the field fills itself in again
        if not typed.strip().isdigit():
            return QValidator.State.Invalid, typed, position
        return super().validate(typed, position)

    def valueFromText(self, typed: str) -> int:
        return int(typed) if typed.strip() else BLANK_SECONDS

    def textFromValue(self, seconds: int) -> str:
        return "" if seconds == BLANK_SECONDS else str(seconds)

    def stepBy(self, steps: int) -> None:  # the arrows stay inside what Apply accepts
        self.setValue(max(MIN_REFRESH_SECONDS, min(MAX_REFRESH_SECONDS, self.value() + steps * self.singleStep())))


class OptionsWindow(QDialog):
    """The options of the monitor in five tabs. Cancel and the close button leave everything as it was."""

    previewed = Signal(object)  # Preferences with the theme, opacity and text size the user is trying out
    saved = Signal(object)  # Preferences the user applied, after they were saved (the demo saves nothing)
    sound_preview = Signal(str, str)  # sound key and custom path; "" uses the bundled WAV
    _save_ended = Signal()  # from the worker that saves

    def __init__(self, get_preferences: Callable[[], Preferences], *, demo: bool, background: Executor,
                 work_area: Callable[[], WorkArea], parent: QWidget | None = None) -> None:
        """get_preferences returns the current preferences; work_area the display area the window must stay in."""
        super().__init__(parent)
        self.setObjectName("options_window")
        self._get_preferences, self._demo, self._background, self._work_area = get_preferences, demo, background, work_area
        prefs = get_preferences()
        self._language = prefs.language
        self._pending: tuple[Future, Preferences] | None = None  # the save under way
        self._abandoned = False  # the monitor is shutting down
        self._opacity = prefs.opacity  # as saved until the slider moves, then a step of the slider
        self._sound_paths = dict(prefs.sound_files)
        self._placed = False
        kind = Qt.WindowType
        self.setWindowFlags(kind.Dialog | kind.CustomizeWindowHint | kind.WindowTitleHint | kind.WindowCloseButtonHint
                            | kind.WindowStaysOnTopHint)
        self.setWindowTitle(self._tr("title"))
        if os.name == "nt":
            self.setWindowIcon(QIcon(str(resource_directory() / "ai-cli-monitor.ico")))

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 12)
        outer.setSpacing(0)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("options_tabs")
        self.tabs.setDocumentMode(True)  # no frame around the pages
        self.tabs.setUsesScrollButtons(False)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setDrawBase(False)  # no line of the system's own under the tabs
        self.integrations = IntegrationTab(demo=demo, language=prefs.language)
        for page, title in ((self._display_page(prefs), "display"), (self._sections_page(prefs), "visible_sections"),
                            (self.integrations, "integrations"), (self._alerts_page(prefs), "alerts"),
                            (self._plugins_page(prefs), "plugins")):
            scrolling = QScrollArea()  # scrolls only on a display too short for the tab
            scrolling.setFrameShape(QFrame.Shape.NoFrame)
            scrolling.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scrolling.setWidgetResizable(True)
            scrolling.setWidget(page)
            for filled in (scrolling.viewport(), page):  # the window's own background shows through
                filled.setAutoFillBackground(False)
            self.tabs.addTab(scrolling, self._tr(title))
        outer.addWidget(self.tabs)
        self._controls = QWidget()
        row = QHBoxLayout(self._controls)
        row.setContentsMargins(16, 0, 16, 0)
        row.setSpacing(7)
        self.save_button = self._button("save_button", self._tr("save"), self.apply)
        self.cancel_button = self._button("cancel_button", self._tr("cancel"), self.reject)
        row.addStretch(1)
        row.addWidget(self.save_button)
        row.addWidget(self.cancel_button)
        outer.addWidget(self._controls)

        # The system styles draw these controls their own way; Fusion draws them in the palette's colors.
        self._fusion = QStyleFactory.create("Fusion")
        self._palette_drawn = [control for kind_of_control in (QComboBox, QSpinBox, QCheckBox, QSlider)
                               for control in self.findChildren(kind_of_control)]
        for control in self._palette_drawn:
            control.setStyle(self._fusion)
        self.ensurePolished()  # a polished window passes its stylesheet on to every control at once
        self._apply_look()
        self._save_ended.connect(self._finish_save)
        self.integrations.changed.connect(self._fit)
        self.tabs.currentChanged.connect(self._tab_changed)
        # Measured with the stylesheet's text sizes: the layouts still remember the sizes from before it.
        for part in self.findChildren(QWidget):
            part.ensurePolished()
            part.updateGeometry()
        for layout in self.findChildren(QLayout):
            layout.invalidate()
        self._fit()

    def _tr(self, key: str, **values: object) -> str:
        return text(self._language, f"options.{key}", **values)

    # Building the tabs

    def _page(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        column = QVBoxLayout(page)
        column.setContentsMargins(16, 12, 16, 18)
        column.setSpacing(6)
        column.setAlignment(Qt.AlignmentFlag.AlignTop)
        return page, column

    def _group(self, column: QVBoxLayout, title: str) -> QVBoxLayout:
        """A bordered card with a bold title; returns the layout its controls go into."""
        frame = QFrame()
        frame.setProperty("role", "options_group")
        inside = QVBoxLayout(frame)
        inside.setContentsMargins(10, 7, 10, 7)
        inside.setSpacing(4)
        heading = QLabel(title)
        heading.setProperty("role", "options_heading")
        inside.addWidget(heading)
        column.addWidget(frame)
        return inside

    def _labeled(self, group: QVBoxLayout, label: str, control: QWidget) -> None:
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        row.addStretch(1)
        row.addWidget(control)
        group.addLayout(row)

    def _picker(self, name: str, choices: list[tuple[str, object]], current: object) -> Picker:
        picker = Picker()
        picker.setObjectName(name)
        picker.setMinimumWidth(112)
        for label, value in choices:
            picker.addItem(label, value)
        picker.setCurrentIndex(picker.findData(current))
        return picker

    def _check(self, name: str, label: str, checked: bool) -> QCheckBox:
        check = QCheckBox(label)
        check.setObjectName(name)
        check.setChecked(checked)
        return check

    def _button(self, name: str, label: str, run: Callable[[], None]) -> QPushButton:
        button = QPushButton(label)
        button.setObjectName(name)
        button.setAutoDefault(False)  # Return in a field must not save or cancel
        button.clicked.connect(lambda _checked=False: run())
        return button

    def _display_page(self, prefs: Preferences) -> QWidget:
        page, column = self._page()
        screen = self._group(column, self._tr("appearance"))
        self.language_picker = self._picker("language_picker", [(name, code) for code, name in LANGUAGE_NAMES.items()],
                                            prefs.language)
        self.theme_picker = self._picker("theme_picker", [(text(self._language, f"theme.{key}"), key) for key in THEMES],
                                         prefs.theme)
        self.text_size_picker = self._picker("text_size_picker", [(f"{size}%", size) for size in TEXT_SCALES],
                                             prefs.text_scale)
        self.window_mode_picker = self._picker("window_mode_picker", [
            (self._tr("window_integrated"), "integrated"), (self._tr("window_split"), "split"),
        ], prefs.window_mode)
        self.presentation_picker = self._picker("presentation_picker", [
            (self._tr("regular_mode"), False), (self._tr("pet_mode"), True),
        ], prefs.pet_mode)
        self._labeled(screen, self._tr("presentation"), self.presentation_picker)
        self._labeled(screen, self._tr("window_mode"), self.window_mode_picker)
        self._labeled(screen, self._tr("language"), self.language_picker)
        self._labeled(screen, self._tr("theme"), self.theme_picker)
        self._labeled(screen, self._tr("text_size"), self.text_size_picker)
        self.opacity_readout = QLabel(f"{prefs.opacity}%")
        self.opacity_readout.setObjectName("opacity_readout")
        self.opacity_readout.setProperty("role", "readout")
        self._labeled(screen, self._tr("opacity"), self.opacity_readout)
        self.opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.opacity_slider.setObjectName("opacity_slider")
        self.opacity_slider.setRange(MIN_OPACITY // OPACITY_STEP, 100 // OPACITY_STEP)
        self.opacity_slider.setPageStep(1)
        self.opacity_slider.setValue(round(prefs.opacity / OPACITY_STEP))
        screen.addWidget(self.opacity_slider)
        self.theme_picker.currentIndexChanged.connect(self._theme_tried)
        self.text_size_picker.currentIndexChanged.connect(self._tried_out)
        self.opacity_slider.valueChanged.connect(self._opacity_tried)

        self.auto_height_check = self._check("auto_height_check", self._tr("window_auto_height"),
                                             prefs.uses_automatic_height)
        screen.addWidget(self.auto_height_check)
        self.compact_mode_check = self._check("compact_mode", self._tr("compact_mode"), prefs.compact_mode)
        screen.addWidget(self.compact_mode_check)
        self.pet_group = self._group(column, self._tr("pet_management"))
        self.pet_options = PetOptions(prefs)
        self.pet_options.error.connect(self._show_error)
        self.pet_options.scale.valueChanged.connect(lambda _value: QTimer.singleShot(0, self, self._fit))
        self.pet_group.addWidget(self.pet_options)
        self.presentation_picker.currentIndexChanged.connect(self._presentation_changed)
        self._presentation_changed()

        behavior = self._group(column, self._tr("behavior"))
        described = QVBoxLayout()
        described.setSpacing(0)
        described.addWidget(QLabel(self._tr("refresh_period")))
        limits = QLabel(f"{MIN_REFRESH_SECONDS}~{MAX_REFRESH_SECONDS}")
        limits.setProperty("role", "hint")
        described.addWidget(limits)
        self.refresh_seconds = RefreshSeconds(prefs.refresh_seconds)
        self.refresh_seconds.setObjectName("refresh_seconds")
        self.refresh_seconds.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.refresh_seconds.setMinimumWidth(88)
        row = QHBoxLayout()
        row.addLayout(described, 1)
        row.addWidget(self.refresh_seconds)
        behavior.addLayout(row)
        self.codex_auto_resume_check = self._check(
            "codex_auto_resume", self._tr("codex_auto_resume"), prefs.codex_auto_resume_since > 0,
        )
        self.codex_auto_resume_check.setToolTip(self._tr("codex_auto_resume_tip"))
        behavior.addWidget(self.codex_auto_resume_check)
        self.antigravity_auto_resume_check = self._check(
            "antigravity_auto_resume", self._tr("antigravity_auto_resume"), prefs.antigravity_auto_resume_since > 0,
        )
        self.antigravity_auto_resume_check.setToolTip(self._tr("antigravity_auto_resume_tip"))
        behavior.addWidget(self.antigravity_auto_resume_check)
        warning_label = QLabel(self._tr("quota_warning_percent"))
        warning_label.setWordWrap(True)
        self.quota_warning_percent = QSpinBox()
        self.quota_warning_percent.setObjectName("quota_warning_percent")
        self.quota_warning_percent.setRange(0, MAX_QUOTA_WARNING_PERCENT)
        self.quota_warning_percent.setSuffix("%")
        self.quota_warning_percent.setValue(prefs.quota_warning_percent)
        self.quota_warning_percent.setAccessibleName(warning_label.text())
        warning_label.setBuddy(self.quota_warning_percent)
        warning_row = QHBoxLayout()
        warning_row.addWidget(warning_label, 1)
        warning_row.addWidget(self.quota_warning_percent)
        behavior.addLayout(warning_row)
        self._autostart_before = startup_shortcut.autostart_enabled()
        self.autostart_check = self._check("autostart_check", self._tr("autostart"), self._autostart_before)
        self.autostart_check.setEnabled(not self._demo and os.name == "nt")
        behavior.addWidget(self.autostart_check)
        logging.info("OPTIONS_OPEN autostart=%s", self._autostart_before)

        sessions = self._group(column, self._tr("sessions"))
        self.paging_check = self._check("paging_check", self._tr("paging"), prefs.session_paging)
        sessions.addWidget(self.paging_check)
        sessions.addWidget(QLabel(self._tr("page_size")))
        grid = QGridLayout()
        grid.setHorizontalSpacing(7)
        grid.setVerticalSpacing(0)
        self._page_fields: dict[str, tuple[str, QLineEdit]] = {}  # by preference name: the service and its field
        for index, (service, key) in enumerate(PAGE_SIZES):
            label = QLabel(service)
            label.setProperty("role", "hint")
            field = QLineEdit(str(getattr(prefs, key)))
            field.setObjectName(key)
            field.setAlignment(Qt.AlignmentFlag.AlignRight)
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            grid.addWidget(label, 0, index)
            grid.addWidget(field, 1, index)
            grid.setColumnStretch(index, 1)  # three fields of one width
            self._page_fields[key] = (service, field)
        sessions.addLayout(grid)
        self.paging_check.toggled.connect(self._paging_toggled)
        self._paging_toggled(prefs.session_paging)
        return page

    def _presentation_changed(self) -> None:
        pet_mode = self.presentation_picker.currentData()
        self.window_mode_picker.setEnabled(not pet_mode)
        self.compact_mode_check.setEnabled(not pet_mode)
        self.auto_height_check.setEnabled(not pet_mode)
        self.pet_group.parentWidget().setVisible(pet_mode)
        if hasattr(self, "_fusion"):
            self._fit()

    def _sections_page(self, prefs: Preferences) -> QWidget:
        page, column = self._page()
        self._section_checks: dict[str, QCheckBox] = {}
        for service, sections in SECTIONS:
            group = self._group(column, service)
            for key, label in sections:
                self._section_checks[key] = self._check(key, self._tr(label), getattr(prefs, key))
                group.addWidget(self._section_checks[key])
        return page

    def _plugins_page(self, prefs: Preferences) -> QWidget:
        page, column = self._page()
        self.stream_deck_status_check = self._check("stream_deck_status", self._tr("external_sharing"),
                                                    prefs.stream_deck_status)
        self.stream_deck_status_check.setEnabled(not self._demo)
        column.addWidget(self.stream_deck_status_check)
        hint = QLabel(self._tr("external_sharing_hint"))
        hint.setProperty("role", "hint")
        hint.setWordWrap(True)
        column.addWidget(hint)
        return page

    def _alerts_page(self, prefs: Preferences) -> QWidget:
        page, column = self._page()
        completion = self._group(column, self._tr("completion"))
        self.notify_sound_check = self._check("notify_sound_check", self._tr("play_sound"), prefs.notify_sound)
        completion.addWidget(self.notify_sound_check)
        quota = self._group(column, self._tr("quota_alerts"))
        self.quota_reset_check = self._check("notify_quota_reset", self._tr("quota_reset"), prefs.notify_quota_reset)
        self.quota_low_check = self._check("notify_quota_low", self._tr("quota_low"), prefs.notify_quota_low)
        quota.addWidget(self.quota_reset_check)
        quota.addWidget(self.quota_low_check)
        self._sound_rows: dict[str, tuple[QLabel, QPushButton]] = {}
        for provider, name in SOUND_PROVIDERS.items():
            group = self._group(column, name)
            for kind in SOUND_KINDS:
                self._add_sound_row(group, provider, kind)
        return page

    def _add_sound_row(self, group: QVBoxLayout, provider: str, kind: str) -> None:
        key = sound_key(provider, kind)
        group.addWidget(QLabel(self._tr(f"sound_{kind}")))
        file_name = QLabel()
        file_name.setObjectName(f"sound_file_{key}")
        file_name.setProperty("role", "file_name")
        file_name.setTextFormat(Qt.TextFormat.PlainText)
        group.addWidget(file_name)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        choose = self._button(f"choose_sound_{key}", self._tr("choose_file"),
                              lambda: self._choose_sound(provider, key))
        preview = self._button(f"preview_sound_{key}", self._tr("preview"),
                               lambda: self.sound_preview.emit(key, self._sound_paths.get(key, "")))
        reset = self._button(f"reset_sound_{key}", self._tr("default"), lambda: self._set_sound(key, ""))
        for button in (choose, preview, reset):
            actions.addWidget(button)
        actions.addStretch(1)
        group.addLayout(actions)
        self._sound_rows[key] = (file_name, reset)
        self._set_sound(key, self._sound_paths.get(key, ""))

    # What the controls do

    def _paging_toggled(self, paging: bool) -> None:
        for _service, field in self._page_fields.values():
            field.setEnabled(paging)

    def _set_sound(self, key: str, path: str) -> None:
        if path:
            self._sound_paths[key] = path
        else:
            self._sound_paths.pop(key, None)
        file_name, reset = self._sound_rows[key]
        name = Path(path).name if path else self._tr("default_sound")
        file_name.setText(name if len(name) <= 32 else name[:19] + "…" + name[-12:])
        file_name.setToolTip(path)
        reset.setEnabled(bool(path))

    def _choose_sound(self, provider: str, key: str) -> None:
        title = self._tr("choose_sound", provider=SOUND_PROVIDERS[provider])
        path, _filter = QFileDialog.getOpenFileName(self, title, "", f"{self._tr('wav')} (*.wav)")
        if not path:
            return
        try:
            wav_duration(Path(path))
        except (OSError, ValueError, EOFError, wave.Error):
            self._show_error(self._tr("sound_error"), self._tr("sound_error_detail"))
            return
        self._set_sound(key, path)

    def _show_error(self, title: str, detail: str) -> None:
        box = QMessageBox(QMessageBox.Icon.Critical, title, detail, QMessageBox.StandardButton.Ok, self)
        box.setTextFormat(Qt.TextFormat.PlainText)  # the detail can come from the system
        box.exec()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Return presses the button that has the focus. In a field it neither saves nor cancels."""
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            focused = self.focusWidget()
            if isinstance(focused, QPushButton):
                focused.click()
            return
        super().keyPressEvent(event)

    def _tried_out(self) -> None:
        """Tell the monitor the theme, opacity and text size chosen now, so the user sees them before saving."""
        if self._pending is None:
            self.previewed.emit(replace(self._get_preferences(), theme=self.theme_picker.currentData(),
                                        opacity=self._opacity, text_scale=self.text_size_picker.currentData()))
            self._color_controls()  # the monitor's new stylesheet reset the palette of the controls under it

    def _theme_tried(self) -> None:
        self._apply_look()
        self._tried_out()

    def _opacity_tried(self, steps: int) -> None:
        self._opacity = steps * OPACITY_STEP
        self.opacity_readout.setText(f"{self._opacity}%")
        self._tried_out()

    def _color_controls(self) -> None:
        theme = self.theme_picker.currentData()
        palette = options_palette(THEMES[theme], theme)
        for control in self._palette_drawn:  # a control with a style of its own does not take the window's palette
            control.setPalette(palette)

    def _apply_look(self) -> None:
        theme = self.theme_picker.currentData()
        colors = THEMES[theme]
        self.setPalette(options_palette(colors, theme))
        self.setStyleSheet(options_stylesheet(colors, theme))
        self._color_controls()
        if os.name == "nt":
            try:
                border, background, title = (QColor(colors[name]).getRgb()[:3] for name in ("border", "bg", "text"))
                paint_caption(int(self.winId()), dark=theme in ("black", "navy"), border=border,
                              background=background, text=title)
            except (AttributeError, OSError, ValueError):
                logging.debug("OPTIONS_TITLE_STYLE_FAILED", exc_info=True)

    def _tab_changed(self, _index: int) -> None:
        if self.tabs.currentWidget().widget() is self.integrations:
            self.integrations.refresh()  # its changed signal fits the window
        else:
            self._fit()

    def _fit(self) -> None:
        """Make the window as tall as the tab in front needs. Title bar and all, it stays inside the display."""
        current = self.tabs.currentWidget().widget()
        self._controls.setVisible(current is not self.integrations)  # integrations are saved as they change
        # The tab widget asks for the height of its tallest tab, so the height of the one in front is set here.
        page_height = (current.heightForWidth(POPUP_WIDTH) if current.hasHeightForWidth()
                       else current.sizeHint().height())
        tab_bar = self.tabs.tabBar().sizeHint().height()
        outer = self.layout()
        area = self._work_area()
        # The title bar and borders the system adds; it tells their size once the window is on screen.
        frame = self.frameGeometry().size() - self.size()
        self.tabs.setFixedHeight(tab_bar + page_height)
        outer.activate()
        too_tall = outer.totalSizeHint().height() + frame.height() - (area[3] - area[1])
        if too_tall > 0:  # the tab scrolls in what the display leaves it
            self.tabs.setFixedHeight(tab_bar + max(SHORTEST_PAGE, page_height - too_tall))
            outer.activate()
        height = outer.totalSizeHint().height()
        self.setFixedSize(POPUP_WIDTH, height)
        parent = self.parentWidget()
        if self._placed:
            anchor = (self.x(), self.y())
        else:
            anchor = (parent.x(), parent.y() + 30) if parent is not None else (0, 0)
        self.move(*popup_position(anchor, (POPUP_WIDTH + frame.width(), height + frame.height()), area))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._placed:
            self._placed = True
            QTimer.singleShot(0, self._fit)  # again, with the size of the title bar

    # Saving

    def apply(self) -> None:
        """Check what was typed, save it away from the screen's thread and close once it is saved."""
        if self._pending is not None:
            return
        try:
            seconds = int(self.refresh_seconds.text().strip())
        except ValueError:
            self._show_error(self._tr("invalid"), self._tr("refresh_number"))
            return
        if not MIN_REFRESH_SECONDS <= seconds <= MAX_REFRESH_SECONDS:
            self._show_error(self._tr("invalid"),
                             self._tr("refresh_range", low=MIN_REFRESH_SECONDS, high=MAX_REFRESH_SECONDS))
            return
        page_sizes = {}
        if self.paging_check.isChecked():
            for key, (service, field) in self._page_fields.items():
                try:
                    count = int(field.text())
                except ValueError:
                    count = 0
                if count < 1:
                    self._show_error(self._tr("invalid"), self._tr("page_size_error", service=service))
                    field.setFocus()
                    return
                page_sizes[key] = count
        current = self._get_preferences()
        automatic = self.auto_height_check.isChecked()
        mode_changed = automatic != current.uses_automatic_height
        capture_height = (mode_changed and not automatic and not current.compact_mode
                          and current.window_mode == "integrated" and not current.pet_mode)
        parent = self.parentWidget()
        height = current.window_height
        if capture_height:
            height = max(MIN_WINDOW_HEIGHT, parent.height() if parent else MIN_WINDOW_HEIGHT)
        try:
            selected_pet = self.pet_options.selected_key(demo=self._demo)
        except OSError:
            self._show_error(self._tr("save_failed"), self._tr("pet_file_error"))
            return
        updated = replace(
            current,
            pet_mode=self.presentation_picker.currentData(),
            pet_pack=selected_pet,
            pet_motion=self.pet_options.motion.isChecked(),
            pet_show_five_hour=self.pet_options.five_hour.isChecked(),
            pet_show_weekly=self.pet_options.weekly.isChecked(),
            pet_scale=self.pet_options.scale.value(),
            window_mode=self.window_mode_picker.currentData(),
            compact_mode=self.compact_mode_check.isChecked(),
            window_auto_height=automatic if mode_changed else current.window_auto_height,
            window_height=height,
            theme=self.theme_picker.currentData(),
            language=self.language_picker.currentData(),
            refresh_seconds=seconds,
            codex_auto_resume_since=(
                current.codex_auto_resume_since or time.time()
            ) if self.codex_auto_resume_check.isChecked() else 0.0,
            antigravity_auto_resume_since=(
                current.antigravity_auto_resume_since or time.time()
            ) if self.antigravity_auto_resume_check.isChecked() else 0.0,
            opacity=self._opacity,
            text_scale=self.text_size_picker.currentData(),
            notify_sound=self.notify_sound_check.isChecked(),
            notify_quota_reset=self.quota_reset_check.isChecked(),
            notify_quota_low=self.quota_low_check.isChecked(),
            quota_warning_percent=self.quota_warning_percent.value(),
            stream_deck_status=self.stream_deck_status_check.isChecked(),
            sound_files=dict(self._sound_paths),
            session_paging=self.paging_check.isChecked(),
            **page_sizes,
            **{key: check.isChecked() for key, check in self._section_checks.items()},
        )
        if self._demo:
            self._close_saved(updated)
            return
        try:
            saving = self._background.submit(save_display_options, updated, self._autostart_before,
                                             self.autostart_check.isChecked(),
                                             **({"capture_height": True} if capture_height else {}))
        except RuntimeError as exc:  # the monitor is shutting down
            self._show_save_error(exc)
            return
        self._pending = (saving, updated)
        self._set_saving(True)
        saving.add_done_callback(self._report_save_ended)

    def _report_save_ended(self, _saving: Future) -> None:
        try:
            self._save_ended.emit()
        except RuntimeError:
            pass  # the window went away with the monitor

    def _set_saving(self, saving: bool) -> None:
        self.tabs.setEnabled(not saving)
        self.cancel_button.setEnabled(not saving)
        self.save_button.setEnabled(not saving)
        self.save_button.setText(self._tr("saving" if saving else "save"))

    def _finish_save(self) -> None:
        if self._pending is None or self._abandoned:
            return
        saving, updated = self._pending
        self._pending = None
        self._set_saving(False)
        try:
            saving.result()
        except CancelledError:
            return  # the monitor is shutting down
        except (OSError, subprocess.SubprocessError) as exc:
            self._show_save_error(exc)
            return
        self._close_saved(updated)

    def _show_save_error(self, error: BaseException) -> None:
        self._show_error(self._tr("save_failed"),
                         self._tr("save_failed_detail", detail=error_text(self._language, error)))

    def _close_saved(self, updated: Preferences) -> None:
        self.saved.emit(updated)
        self.accept()

    def reject(self) -> None:
        """Cancel, Escape and the close button. A save under way ends first."""
        if self._pending is None:
            super().reject()

    def abandon(self) -> Future | None:
        """The monitor is shutting down: report and show nothing more. Returns the save still under way, if any."""
        self._abandoned = True
        return self._pending[0] if self._pending is not None else None
