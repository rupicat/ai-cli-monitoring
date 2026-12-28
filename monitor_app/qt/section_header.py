"""Draw a service's section heading: its icon and name on a band in the service's color."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QBitmap, QColor, QGuiApplication, QPainter, QPaintEvent, QPixmap, QRegion
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget

from monitor_app.app_storage import resource_directory
from monitor_app.monitor_i18n import text
from monitor_app.qt.theme import role_label
from monitor_app.session_display import mix_color


def icon_pixmap(name: str, size: int = 16, *, fit_visible: bool = False) -> QPixmap:
    """Draw a bundled icon, optionally fitting its visible artwork to a shared size."""
    pixmap = QPixmap(str(resource_directory() / "assets" / f"{name}.png"))
    if fit_visible and not pixmap.isNull():
        if pixmap.hasAlphaChannel():
            mask = QBitmap.fromImage(pixmap.toImage().createAlphaMask())
            bounds = QRegion(mask).boundingRect()
            if not bounds.isEmpty():
                pixmap = pixmap.copy(bounds)
        pixels = round(size * QGuiApplication.primaryScreen().devicePixelRatio())
        pixmap = pixmap.scaled(pixels, pixels, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(pixels / size)
    elif pixmap.width() > size:
        pixels = min(pixmap.width(), round(size * QGuiApplication.primaryScreen().devicePixelRatio()))
        pixmap = pixmap.scaled(pixels, pixels, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(pixels / size)
    return pixmap


class SectionHeader(QWidget):
    """A service's icon and name on a band tinted and striped in the service's color."""

    def __init__(self, name: str, title: str, accent_key: str, colors: Callable[[], dict[str, str]],
                 is_dark: Callable[[], bool], *, gap: int) -> None:
        """gap is the clear space kept under the band."""
        super().__init__()
        self.setObjectName(name)
        self._accent_key, self._colors, self._is_dark = accent_key, colors, is_dark
        self.set_gap(gap)
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(12, 8, 9, 8)
        self._row.setSpacing(6)
        self.icon = QLabel()
        heading = role_label("heading", wrap=False, inset=0)
        heading.setText(title)
        self._row.addWidget(self.icon)
        self._row.addWidget(heading)
        self._row.addStretch(1)
        self.usage_summary = role_label("note", inset=0)
        self.usage_summary.setObjectName("usage_summary")
        self.usage_summary.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.usage_summary.hide()
        self._row.addWidget(self.usage_summary, 1)
        self.usage_toggle = QToolButton()
        self.usage_toggle.setObjectName("usage_toggle")
        self.usage_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.usage_toggle.setAutoRaise(True)
        self.usage_toggle.setFixedSize(16, 16)
        self.usage_toggle.hide()
        self._row.addWidget(self.usage_toggle)

    def set_gap(self, gap: int) -> None:
        self.setContentsMargins(0, 0, 0, gap)

    def add_mark(self, mark: QWidget) -> None:
        """Put a small widget at the right end of the band."""
        self._row.addWidget(mark)

    def show_usage_control(self, *, enabled: bool, collapsed: bool, summary: str,
                           detail: str, language: str, compact: bool = False) -> None:
        wording = text(language, "usage.expand" if collapsed else "usage.collapse")
        self.usage_toggle.setArrowType(Qt.ArrowType.RightArrow if collapsed else Qt.ArrowType.DownArrow)
        self.usage_toggle.setToolTip(wording)
        self.usage_toggle.setAccessibleName(wording)
        self.usage_toggle.setVisible(enabled and not compact)
        self.usage_summary.setText(summary)
        self.usage_summary.setToolTip(detail)
        show_summary = enabled and collapsed
        self._row.setStretch(2, 0 if show_summary else 1)
        self.usage_summary.setVisible(show_summary)

    def paintEvent(self, _event: QPaintEvent) -> None:
        c = self._colors()
        accent = c[self._accent_key]
        fill = mix_color(c["bg"], accent, .16 if self._is_dark() else .09)
        band = self.contentsRect()
        painter = QPainter(self)
        painter.setClipRect(band)
        painter.fillRect(band, QColor(fill))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Diagonal lines over the right part of the band, stronger toward the edge.
        first = band.width() * 57 // 100
        for x in range(first, band.width(), 8):
            strength = .04 + .10 * (x - first) / max(1, band.width() - first)
            painter.setPen(QColor(mix_color(fill, accent, strength)))
            painter.drawLine(x, band.height(), x + band.height(), 0)
