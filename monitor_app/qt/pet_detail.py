"""Draw an anchored service summary for the pet and reveal one service's details inline."""
from __future__ import annotations

import sys
from functools import partial

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from monitor_app.monitor_i18n import text
from monitor_app.qt.pet_window import GAP, SERVICES, PetWindow, StatusDot, status_color
from monitor_app.qt.section_header import icon_pixmap
from monitor_app.qt.theme import stylesheet, text_pixels
from monitor_app.qt.usage_panel import QuotaBar
from monitor_app.usage_display import quota_color, short_quota_label


SERVICE_KEYS = ("claude", "codex", "antigravity")
ACCENTS = {"claude": "claude", "codex": "accent", "antigravity": "action"}
TAIL = 9
CORNER_RADIUS = 10
WIDTH = 324
HEIGHT_LIMIT = 530


class QuotaMeter(QWidget):
    """A remaining percentage above a short bar in the pet popup."""

    def __init__(self, colors) -> None:
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(3)
        labels = QHBoxLayout()
        self.duration, self.value = QLabel(), QLabel()
        self.duration.setObjectName("pet_quota_text")
        self.value.setObjectName("pet_quota_text")
        labels.addWidget(self.duration)
        labels.addStretch(1)
        labels.addWidget(self.value)
        column.addLayout(labels)
        self.bar = QuotaBar(colors, height=4)
        column.addWidget(self.bar)

    def show_quota(self, minutes, quota, language, color) -> None:
        self.setAccessibleName(short_quota_label(minutes, language))
        self.duration.setText(quota.reset_text(language, compact=True) if quota is not None else "—")
        self.value.setText(f"{quota.remaining}%" if quota is not None else "—")
        style = f"color: {color};"
        if self.value.styleSheet() != style:
            self.value.setStyleSheet(style)
        self.bar.show_share(quota.remaining if quota is not None else 0, color)


class QuotaMeters(QWidget):
    """Lay out the enabled quota periods across one row."""

    def __init__(self, colors) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(0, 0, 0, 0)
        self.meters = {minutes: QuotaMeter(colors) for minutes in (300, 10080)}
        for meter in self.meters.values():
            layout.addWidget(meter, 1)

    def show_quotas(self, quotas, prefs, colors, accent) -> None:
        by_duration = {quota.duration_minutes: quota for quota in quotas}
        for minutes, enabled in ((300, prefs.pet_show_five_hour), (10080, prefs.pet_show_weekly)):
            meter = self.meters[minutes]
            meter.setVisible(enabled)
            if enabled:
                quota = by_duration.get(minutes)
                color = (quota_color(quota.remaining, accent, prefs.quota_warning_percent)
                         if quota is not None else colors["muted"])
                meter.show_quota(minutes, quota, prefs.language, color)


class ServiceCard(QWidget):
    """A clickable service summary that expands to show its sessions."""

    def __init__(self, name, icon, colors) -> None:
        super().__init__()
        self.summary = QPushButton()
        self.summary.setObjectName("pet_summary")
        self.summary.setCheckable(True)
        self.summary.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.summary.setMinimumHeight(53)
        self.summary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.summary.setAccessibleName(name)
        heading = QGridLayout(self.summary)
        heading.setContentsMargins(12, 8, 12, 8)
        heading.setHorizontalSpacing(8)
        heading.setVerticalSpacing(3)
        heading.setColumnStretch(1, 1)
        self.icon = QLabel()
        self.icon.setFixedWidth(26)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon.setPixmap(icon_pixmap(icon, 20, fit_visible=True))
        heading.addWidget(self.icon, 0, 0, 2, 1, Qt.AlignmentFlag.AlignVCenter)
        title = QLabel(name)
        title.setObjectName("pet_service_title")
        heading.addWidget(title, 0, 1)
        self.dot = StatusDot(7)
        self.status = QLabel()
        self.status.setObjectName("pet_summary_status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        state = QHBoxLayout()
        state.setSpacing(5)
        state.addWidget(self.dot)
        state.addWidget(self.status)
        heading.addLayout(state, 0, 2)
        self.quota = QuotaMeters(colors)
        heading.addWidget(self.quota, 1, 1, 1, 2)
        for part in self.summary.findChildren(QWidget):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.details = QWidget()
        self.content = QVBoxLayout(self.details)
        self.content.setContentsMargins(0, 3, 0, 4)
        self.content.setSpacing(4)
        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.summary)
        layout.addWidget(self.details)
        self.details.hide()


class PetDetail(QWidget):
    """An independent, rounded popup with a pointer and a scrollable body."""

    def __init__(self, pet: PetWindow, colors) -> None:
        kind = Qt.WindowType.Window if sys.platform == "darwin" else Qt.WindowType.Tool
        super().__init__(None, kind | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_AlwaysShowToolTips)
        self.setObjectName("pet_detail")
        self._pet, self._colors = pet, colors
        self._tail_below = True
        self._tail_x = 0
        self._style_key = None
        self._layout = QVBoxLayout(self)
        self._layout.setSpacing(0)
        # SessionList retains its widget styles inside this surface.
        self.surface = QWidget()
        self.surface.setObjectName("monitor_window")
        self._layout.addWidget(self.surface)
        column = QVBoxLayout(self.surface)
        # Keep the scroll viewport clear of the curved bottom corners.
        column.setContentsMargins(1, 1, 1, CORNER_RADIUS)
        column.setSpacing(0)
        header = self.header = QFrame()
        header.setObjectName("pet_detail_header")
        toolbar = QHBoxLayout(header)
        toolbar.setContentsMargins(12, 3, 8, 3)
        toolbar.setSpacing(4)
        self.app_icon = QLabel()
        self.app_icon.setObjectName("pet_detail_app_icon")
        self.app_icon.setPixmap(icon_pixmap("ai-cli-monitor"))
        self.title = QLabel("AI CLI Monitoring")
        self.title.setObjectName("pet_detail_title")
        self.close_button = QPushButton("×")
        self.close_button.setObjectName("pet_detail_close")
        self.options_button = QPushButton()
        self.options_button.setObjectName("pet_detail_options")
        self.options_button.setIconSize(QSize(16, 14))
        self.refresh_button = QPushButton("↻")
        self.refresh_button.setObjectName("pet_detail_refresh")
        self.close_button.clicked.connect(self.hide)
        toolbar.addWidget(self.app_icon)
        toolbar.addSpacing(3)
        toolbar.addWidget(self.title, 1)
        for button in (self.options_button, self.refresh_button, self.close_button):
            button.setFixedSize(25, 25)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            toolbar.addWidget(button)
        column.addWidget(header)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("monitor_scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setObjectName("monitor_body")
        content = QVBoxLayout(body)
        content.setAlignment(Qt.AlignmentFlag.AlignTop)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        self.cards = {}
        for service, name, icon in zip(SERVICE_KEYS, SERVICES, ("claude", "gpt-dark", "antigravity"), strict=True):
            card = self.cards[service] = ServiceCard(name, icon, colors)
            card.summary.toggled.connect(partial(self._toggle_card, service))
            content.addWidget(card)
        self.shared_quota = QWidget()
        shared = QVBoxLayout(self.shared_quota)
        shared.setContentsMargins(46, 4, 12, 5)
        shared.setSpacing(4)
        self.shared_title = QLabel()
        self.shared_title.setObjectName("pet_quota_text")
        self.shared_meters = QuotaMeters(colors)
        shared.addWidget(self.shared_title)
        shared.addWidget(self.shared_meters)
        self.cards["antigravity"].content.addWidget(self.shared_quota)
        self.shared_quota.hide()
        body.installEventFilter(self)
        self.scroll.setWidget(body)
        column.addWidget(self.scroll)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self.reposition)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self).activated.connect(self.hide)

    def work_area(self) -> tuple[int, int, int, int]:
        return self._pet.work_area()

    def attach(self, service: str, sessions: QWidget) -> None:
        card = self.cards[service]
        card.sessions = sessions
        card.content.addWidget(sessions)

    def _toggle_card(self, service: str, shown: bool) -> None:
        card = self.cards[service]
        has_shared_quota = service == "antigravity" and not self.shared_quota.isHidden()
        show_details = shown and (not card.sessions.isHidden() or has_shared_quota)
        if show_details == card.details.isHidden():
            card.details.setVisible(show_details)
            self._fit_timer.start(0)

    def refresh(self, prefs, summaries, usage) -> None:
        colors, language = self._colors(), prefs.language
        if (prefs.theme, prefs.text_scale, language) != self._style_key:
            self._style_key = prefs.theme, prefs.text_scale, language
            self.setWindowTitle(text(language, "app.title"))
            self.shared_title.setText(text(language, "usage.antigravity_claude_gpt"))
            gpt_icon = "gpt-dark" if prefs.theme in ("black", "navy") else "gpt-light"
            self.cards["codex"].icon.setPixmap(icon_pixmap(gpt_icon, 20, fit_visible=True))
            options_name = text(language, "options.button")
            self.options_button.setAccessibleName(options_name)
            self.options_button.setToolTip(options_name)
            self.refresh_button.setAccessibleName(text(language, "app.refresh"))
            self.close_button.setToolTip(text(language, "pet.open_detail"))
            normal = min(16, text_pixels(10, prefs.text_scale))
            small = min(14, text_pixels(8, prefs.text_scale))
            self.setStyleSheet(stylesheet(colors, prefs.text_scale) + f"""
                #monitor_window {{ background: transparent; }}
                #pet_detail_header {{ border: none; }}
                #pet_summary {{ border: none; border-top: 1px solid {colors['track']};
                                background: transparent; text-align: left; }}
                #pet_summary:hover, #pet_summary:focus {{ background: {colors['track']}; }}
                #pet_detail_header QLabel, #pet_summary QLabel {{ font-family: "Segoe UI", sans-serif; font-size: {normal}px; }}
                #pet_detail_header #pet_detail_title, #pet_summary #pet_service_title {{ font-weight: bold; }}
                QLabel#pet_quota_text, #pet_summary QLabel#pet_summary_status {{ font-size: {small}px; }}
                #pet_quota_text {{ color: {colors['muted']}; }}
                #pet_detail_header QPushButton {{ font-size: 17px; border: none; background: transparent; }}
                #pet_detail_header QPushButton:hover {{ background: {colors['track']}; border-radius: 5px; }}
                #pet_detail_header QPushButton:focus {{ border: 1px solid {colors['action']}; border-radius: 5px; }}
                #pet_detail_refresh {{ color: {colors['action']}; }}
                #pet_detail_close {{ color: {colors['muted']}; }}
            """)
            self.update()
        self.setWindowOpacity(prefs.opacity / 100)
        for service, (state, caption) in zip(SERVICE_KEYS, summaries, strict=True):
            card = self.cards[service]
            usage_on, sessions_on = {
                "claude": (prefs.show_claude_usage, prefs.show_claude_sessions),
                "codex": (prefs.show_gpt_usage, prefs.show_gpt_sessions),
                "antigravity": (prefs.show_antigravity_usage, prefs.show_antigravity_sessions),
            }[service]
            usage_on = usage_on and (prefs.pet_show_five_hour or prefs.pet_show_weekly)
            card.setVisible(usage_on or sessions_on)
            card.quota.setVisible(usage_on)
            card.sessions.setVisible(sessions_on)
            if service == "antigravity":
                self._refresh_shared_quota(usage, prefs, colors, usage_on)
            self._toggle_card(service, card.summary.isChecked())
            card.dot.set_state(status_color(state, colors), filled=state != "idle")
            if card.status.text() != caption:
                card.status.setText(caption)
            if not usage_on:
                card.summary.setToolTip("")
                continue
            group = "gemini" if service == "antigravity" else None
            quotas, detail = usage.summary_quotas(service, language, antigravity_group=group)
            card.summary.setToolTip(detail or (usage.empty_summary(service, language) if not quotas else ""))
            card.quota.show_quotas(quotas, prefs, colors, colors[ACCENTS[service]])

    def _refresh_shared_quota(self, usage, prefs, colors, enabled: bool) -> None:
        if not enabled:
            self.shared_quota.hide()
            return
        quotas, detail = usage.summary_quotas("antigravity", prefs.language, antigravity_group="claude_gpt")
        has_enabled_quota = any(
            (quota.duration_minutes == 300 and prefs.pet_show_five_hour)
            or (quota.duration_minutes == 10080 and prefs.pet_show_weekly)
            for quota in quotas
        )
        self.shared_quota.setVisible(has_enabled_quota)
        if has_enabled_quota:
            self.shared_quota.setToolTip(detail)
            self.shared_meters.show_quotas(quotas, prefs, colors, colors[ACCENTS["antigravity"]])

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest and hasattr(self, "_fit_timer") and self.isVisible():
            self._fit_timer.start(0)
        return super().eventFilter(watched, event)

    def reposition(self) -> None:
        left, top, right, bottom = self._pet.work_area()
        width = min(WIDTH, right - left)
        anchor = self._pet.portrait_anchor()
        aim = anchor.center().x()
        x = max(left, min(aim - round(width * .15), right - width))
        self.scroll.widget().layout().activate()
        layout = self.scroll.widget().layout()
        body_height = layout.totalHeightForWidth(width - 2) if layout.hasHeightForWidth() else layout.sizeHint().height()
        margins = self.surface.layout().contentsMargins()
        chrome = self.header.sizeHint().height() + margins.top() + margins.bottom()
        wanted = min(HEIGHT_LIMIT, max(0, body_height) + chrome + TAIL)
        above_edge = anchor.top() - GAP
        below_edge = anchor.bottom() + 1 + GAP
        above, below = above_edge - top, bottom - below_edge
        tail_below = above >= wanted or above >= below
        height = min(wanted, max(TAIL + chrome + 1, above if tail_below else below), bottom - top)
        y = above_edge - height if tail_below else below_edge
        y = max(top, min(y, bottom - height))
        tail_x = max(18, min(aim - x, width - 18))
        if (tail_below, tail_x) != (self._tail_below, self._tail_x):
            self._tail_below, self._tail_x = tail_below, tail_x
            self.update()
        self._layout.setContentsMargins(0, 0 if tail_below else TAIL, 0, TAIL if tail_below else 0)
        if self.geometry().getRect() != (x, y, width, height):
            self.setGeometry(x, y, width, height)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._pet.set_summary_visible(False)
        self.reposition()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._pet.set_summary_visible(True)

    def paintEvent(self, _event) -> None:
        colors = self._colors()
        y = 0 if self._tail_below else TAIL
        panel = QRectF(.6, y + .6, self.width() - 1.2, self.height() - TAIL - 1.2)
        pointer = QPainterPath()
        edge = panel.bottom() if self._tail_below else panel.top()
        pointer.moveTo(self._tail_x - 8, edge + (-1 if self._tail_below else 1))
        pointer.lineTo(QPointF(self._tail_x, edge + (TAIL - 1 if self._tail_below else 1 - TAIL)))
        pointer.lineTo(self._tail_x + 8, edge + (-1 if self._tail_below else 1))
        pointer.closeSubpath()
        shape = QPainterPath()
        shape.addRoundedRect(panel, CORNER_RADIUS, CORNER_RADIUS)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(colors["bg"]))
            painter.setPen(QPen(QColor(colors["border"]), 1))
            painter.drawPath(shape.united(pointer))
