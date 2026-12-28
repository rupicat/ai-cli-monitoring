"""Draw the AI usage cards with their remaining-share bars."""
from __future__ import annotations

import queue
import time
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from monitor_app import usage_display
from monitor_app.antigravity_usage import AntigravityQuota
from monitor_app.claude_usage import ClaudeUsage
from monitor_app.monitor_i18n import Message, text
from monitor_app.monitor_usage import Quota
from monitor_app.quota_alerts import DEFAULT_QUOTA_WARNING_PERCENT
from monitor_app.qt.theme import FONT_FAMILY, SECTION_SIDE_PADDING, role_label, set_look, text_pixels

BAR_HEIGHT = 6
COMPACT_BAR_HEIGHT = 3
STALE_RED = "#e5484d"
Colors = Callable[[], dict[str, str]]
ANTIGRAVITY_GROUPS = ("gemini", "claude_gpt")
DEMO_ANTIGRAVITY_QUOTAS = [
    AntigravityQuota("gemini", 300, 92, None),
    AntigravityQuota("gemini", 10080, 48, None),
    AntigravityQuota("claude_gpt", 300, 100, None),
    AntigravityQuota("claude_gpt", 10080, 100, None),
]


class QuotaBar(QWidget):
    """A rounded track filled from the left by the share that remains."""

    def __init__(self, colors: Colors, *, height: int = BAR_HEIGHT) -> None:
        super().__init__()
        self._colors = colors
        self.remaining, self.color = 0, ""
        self.setFixedHeight(height)

    def show_share(self, remaining: int, color: str) -> None:
        if (remaining, color) != (self.remaining, self.color):
            self.remaining, self.color = remaining, color
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        width, height = self.width(), self.height()
        for extent, color in ((width, self._colors()["track"]), (round(width * self.remaining / 100), self.color)):
            if extent > 0:
                painter.setBrush(QColor(color))
                # A fill narrower than the bar is tall stays a rounded sliver, as wide as it should be.
                painter.drawRoundedRect(QRectF(0, 0, extent, height), min(height, extent) / 2, height / 2)


class QuotaCard(QWidget):
    """One quota: its name, the share left, the bar and when it resets."""

    def __init__(self, colors: Colors) -> None:
        super().__init__()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 5)
        frame = QFrame()
        frame.setProperty("role", "quota_card")
        outer.addWidget(frame)
        column = QVBoxLayout(frame)
        column.setContentsMargins(9, 5, 9, 5)
        column.setSpacing(3)
        caption = QHBoxLayout()
        caption.setSpacing(4)
        self.title = role_label("quota_title")
        self.value = role_label("quota_value", wrap=False, inset=2)
        self.unit = role_label("quota_unit", wrap=False, inset=2)
        caption.addWidget(self.title, 1)
        caption.addWidget(self.value)
        caption.addWidget(self.unit)
        self.bar = QuotaBar(colors)
        self.reset = role_label("note", inset=2)
        column.addLayout(caption)
        column.addWidget(self.bar)
        column.addWidget(self.reset)
        self._amount_color = ""

    def show_quota(self, quota: Quota, language: str, color: str, *, hide_missing_reset: bool = False) -> None:
        self.title.setText(quota.label_for(language))
        self.value.setText(f"{quota.remaining}%")
        self.unit.setText(text(language, "usage.left"))
        has_reset = quota.resets_at is not None or not hide_missing_reset
        self.reset.setVisible(has_reset)
        if has_reset:
            self.reset.setText(quota.reset_text(language))
        self.bar.show_share(quota.remaining, color)
        if color != self._amount_color:
            self._amount_color = color
            for label in (self.value, self.unit):
                label.setStyleSheet(f"color: {color};")


class CompactQuotaRow(QWidget):
    """Show one remaining limit and its reset above a thin bar."""

    def __init__(self, colors: Colors) -> None:
        super().__init__()
        self.setObjectName("compact_quota_row")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        caption = QHBoxLayout()
        caption.setSpacing(8)
        self.amount = role_label("note", wrap=False, inset=0)
        self.reset = role_label("note", inset=0)
        self.reset.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        caption.addWidget(self.amount)
        caption.addWidget(self.reset, 1)
        self.bar = QuotaBar(colors, height=COMPACT_BAR_HEIGHT)
        column.addLayout(caption)
        column.addWidget(self.bar)

    def show_quota(self, quota: Quota, language: str, color: str, *, hide_missing_reset: bool = False) -> None:
        self.amount.setText(_quota_amount(quota, language))
        self.reset.setVisible(quota.resets_at is not None or not hide_missing_reset)
        self.reset.setText(quota.reset_text(language))
        self.bar.show_share(quota.remaining, color)


class CompactUsage(QWidget):
    """Place the condensed quota rows together, above the service's session status."""

    def __init__(self, colors: Colors) -> None:
        super().__init__()
        self.setObjectName("compact_usage")
        column = QVBoxLayout(self)
        column.setContentsMargins(SECTION_SIDE_PADDING, 2, SECTION_SIDE_PADDING, 5)
        column.setSpacing(4)
        self.status = role_label("note", inset=0)
        self.rows = [CompactQuotaRow(colors), CompactQuotaRow(colors)]
        column.addWidget(self.status)
        for row in self.rows:
            column.addWidget(row)


def _quota_amount(quota: Quota, language: str) -> str:
    window = usage_display.short_quota_label(quota.duration_minutes, language)
    return f"{window} {quota.remaining}%".strip()


class StaleMark(QWidget):
    """The red ! beside the Claude heading while the saved Claude usage is old. Its tooltip says why."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("stale_mark")
        self.setFixedSize(13, 13)
        self.setCursor(Qt.CursorShape.WhatsThisCursor)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(STALE_RED))
        circle = QRectF(0, 0, 12, 12)
        painter.drawEllipse(circle)
        font = QFont(FONT_FAMILY)
        font.setPixelSize(text_pixels(7, 100))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(circle, Qt.AlignmentFlag.AlignCenter, "!")


class UsagePanel:
    """Keep the most recent usage readings and draw them below each section heading."""

    def __init__(self, colors: Colors, inbox: queue.Queue[tuple[str, Any]], *, demo: bool,
                 warning_percent: int = DEFAULT_QUOTA_WARNING_PERCENT) -> None:
        """inbox carries the Codex usage poller's "ok", "loading" and "error" events."""
        self._colors, self._inbox, self._demo = colors, inbox, demo
        self.warning_percent = warning_percent
        self.current: tuple[str, list[Quota], Message | None] | None = None  # plan, quotas, extra credits
        self.last_error: Message | str = ""
        self.is_loading = True
        self.claude_usage = ClaudeUsage()
        self._codex_updated_at = 0.0
        self._antigravity_updated_at = 0.0
        self._antigravity_quotas: list[AntigravityQuota] = []
        self._antigravity_failed = False

        self.stale_mark = StaleMark()
        self.stale_mark.hide()
        self.claude = QWidget()
        self.claude.setObjectName("claude_usage")
        self._claude_empty = role_label("note")
        self._claude_empty.setContentsMargins(3, 3, 3, 7)
        self._claude_cards = [QuotaCard(colors) for _ in range(2)]
        self._regular: dict[str, QWidget] = {}
        self._compact: dict[str, CompactUsage] = {}
        self._fill_section("claude", self.claude, self._claude_empty, *self._claude_cards)
        self.antigravity = QWidget()
        self.antigravity.setObjectName("antigravity_usage")
        self._ag_status = role_label("note")
        self._ag_status.setContentsMargins(3, 3, 3, 7)
        parts = [self._ag_status]
        self._ag_groups = {}
        for group in ANTIGRAVITY_GROUPS:
            title = role_label("quota_title", inset=2)
            title.setContentsMargins(3, 3, 3, 4)
            cards = [QuotaCard(colors), QuotaCard(colors)]
            self._ag_groups[group] = title, cards
            parts.extend((title, *cards))
        self._fill_section("antigravity", self.antigravity, *parts)
        self.codex = QWidget()
        self.codex.setObjectName("codex_usage")
        self._status = role_label("note")
        self._status.setContentsMargins(3, 3, 3, 10)
        self._codex_cards = [QuotaCard(colors) for _ in range(2)]
        self._credits = role_label("note")
        self._credits.setContentsMargins(3, 3, 3, 11)
        self._fill_section("codex", self.codex, self._status, *self._codex_cards, self._credits)

    def _fill_section(self, service: str, section: QWidget, *parts: QWidget) -> None:
        outer = QVBoxLayout(section)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        regular = self._regular[service] = QWidget()
        compact = self._compact[service] = CompactUsage(self._colors)
        outer.addWidget(regular)
        outer.addWidget(compact)
        compact.hide()

        column = QVBoxLayout(regular)
        column.setContentsMargins(SECTION_SIDE_PADDING, 0, SECTION_SIDE_PADDING, 0)
        column.setSpacing(0)
        for part in parts:
            part.hide()
            column.addWidget(part)

    def _show_cards(self, cards: list[QuotaCard] | list[CompactQuotaRow], quotas: list[Quota],
                    accent_key: str, language: str,
                    *, hide_missing_reset: bool = False) -> None:
        accent = self._colors()[accent_key]
        for index, card in enumerate(cards):
            card.setVisible(index < len(quotas))
            if index < len(quotas):
                quota = quotas[index]
                color = usage_display.quota_color(quota.remaining, accent, self.warning_percent)
                card.show_quota(quota, language, color, hide_missing_reset=hide_missing_reset)

    def show_claude(self, usage: ClaudeUsage, language: str, *, visible: bool = True) -> None:
        """Show the Claude usage read from the status line. visible is False while the section is not on screen."""
        self.claude_usage = usage
        quotas = usage_display.claude_quotas(usage)
        self._show_cards(self._claude_cards, quotas, "claude", language)
        self._claude_empty.setText(text(language, "usage.claude_empty"))
        self._claude_empty.setVisible(not quotas)
        stale = visible and not self._demo and usage_display.claude_usage_is_stale(usage, quotas)
        self.stale_mark.setVisible(stale)
        self.stale_mark.setToolTip(usage_display.stale_message(usage, language) if stale else "")

    def show_antigravity(self, quotas: list[AntigravityQuota], language: str, *,
                         loading: bool, failed: bool, updated_at: float) -> None:
        self._antigravity_updated_at = updated_at
        if self._demo:
            quotas = DEMO_ANTIGRAVITY_QUOTAS
        self._antigravity_quotas, self._antigravity_failed = quotas, failed and not loading
        messages = []
        if self._demo:
            messages.append(text(language, "usage.demo"))
        elif loading and (failed or not quotas):
            messages.append(text(language, "usage.loading"))
        elif failed:
            messages.append(text(language, "usage.antigravity_unavailable"))
            if quotas:
                messages.append(text(language, "usage.previous"))
        elif not quotas:
            messages.append(text(language, "usage.loading"))
        self._ag_status.setText("\n".join(messages))
        self._ag_status.setVisible(bool(messages))
        for group, (title, cards) in self._ag_groups.items():
            windows = [
                Quota("", q.remaining_percent, int(q.reset_at) if q.reset_at is not None else None, q.duration_minutes)
                for q in quotas if q.group == group
            ]
            title.setText(text(language, f"usage.antigravity_{group}"))
            title.setVisible(bool(windows))
            self._show_cards(cards, windows, "action", language, hide_missing_reset=True)

    def read_updates(self) -> None:
        """Take in what the Codex usage poller reported since the last call."""
        while True:
            try:
                event, data = self._inbox.get_nowait()
            except queue.Empty:
                return
            if event == "ok":
                self.current, self.last_error, self.is_loading = data, "", False
                self._codex_updated_at = time.time()
            elif event == "loading":
                self.last_error, self.is_loading = "", True
            elif event == "error":
                self.last_error, self.is_loading = data, False

    @property
    def codex_updated_at(self) -> float:
        return self._codex_updated_at

    def show_codex(self, language: str) -> None:
        """Show the Codex usage last read, or what is going on while there is none."""
        status = usage_display.gpt_status_text(language, last_error=self.last_error, has_usage=bool(self.current),
                                               demo=self._demo, loading=self.is_loading)
        self._status.setText(status or "")
        self._status.setVisible(status is not None)
        set_look(self._status, "problem", "true" if self.last_error else "false")
        _plan, quotas, credits = self.current or ("", [], None)
        self._show_cards(self._codex_cards, quotas, "accent", language)
        self._credits.setText(credits.render(language) if credits else "")
        self._credits.setVisible(bool(credits))

    def show_compact(self, service: str, language: str, *, enabled: bool) -> None:
        self._regular[service].setVisible(not enabled)
        panel = self._compact[service]
        panel.setVisible(enabled)
        if not enabled:
            return
        quotas, detail = self.summary_quotas(service, language)
        panel.setToolTip(detail)
        panel.status.setText(self.empty_summary(service, language))
        panel.status.setVisible(not quotas)
        accent_key = {"claude": "claude", "antigravity": "action", "codex": "accent"}[service]
        self._show_cards(panel.rows, quotas, accent_key, language)

    def compact_usage(self, service: str, language: str) -> tuple[str, str]:
        """Return the heading summary when regular usage cards are collapsed."""
        quotas, detail = self.summary_quotas(service, language)
        summary = " · ".join(_quota_amount(quota, language) for quota in quotas)
        return summary or self.empty_summary(service, language), detail

    def empty_summary(self, service: str, language: str) -> str:
        if service == "antigravity":
            key = "usage.unavailable_short" if self._antigravity_failed else "usage.loading_short"
            return text(language, key)
        return "—"

    def summary_quotas(self, service: str, language: str, *,
                       antigravity_group: str | None = None) -> tuple[list[Quota], str]:
        """Pair each window's lowest remaining quota with its own reset time."""
        if service == "antigravity":
            if not self._antigravity_quotas:
                return [], self._ag_status.text()
            values = [
                (Quota("", q.remaining_percent, int(q.reset_at) if q.reset_at is not None else None, q.duration_minutes),
                 text(language, f"usage.antigravity_{q.group}"))
                for q in self._antigravity_quotas if antigravity_group is None or q.group == antigravity_group
            ]
        else:
            quotas = (usage_display.claude_quotas(self.claude_usage) if service == "claude"
                      else self.current[1] if self.current else [])
            values = [(quota, quota.label_for(language)) for quota in quotas]

        lowest: dict[int | None, Quota] = {}
        for quota, _ in sorted(values, key=lambda item: (item[0].remaining, item[0].resets_at or float("inf"))):
            lowest.setdefault(quota.duration_minutes, quota)
        details = [f"{label} · {_quota_amount(quota, language)} · {quota.reset_text(language)}"
                   for quota, label in values]
        return sorted(lowest.values(), key=lambda quota: quota.duration_minutes or 0), "\n".join(details)

    def last_refresh_message(self, language: str) -> str:
        return usage_display.last_refresh_message(
            self.claude_usage, self._codex_updated_at, language, antigravity_updated_at=self._antigravity_updated_at,
        )
