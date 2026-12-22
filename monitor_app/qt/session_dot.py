"""Draw the session status dots and pulse the ones whose session is working or waiting."""
from __future__ import annotations

import math
import os
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QHideEvent, QPainter, QPaintEvent, QPen, QShowEvent
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid

from monitor_app.session_display import DOT_STYLES

PULSE_INTERVAL_MS = 100
PULSE_DEPTH = .75  # how far a pulsing dot fades into what is behind it
RING_WIDTH = 1.5


def motion_enabled() -> bool:
    """False when the user turned animations off in Windows."""
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes

    enabled = wintypes.BOOL()
    if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):  # SPI_GETCLIENTAREAANIMATION
        return bool(enabled.value)
    return True


class SessionDot(QWidget):
    """One status dot: a filled circle, or a ring for an idle session. SessionDots sets what it shows."""

    def __init__(self, dots: SessionDots, size: int) -> None:
        super().__init__()
        self._dots = dots
        self.state = ""
        self.fade = 0.0  # 0 is the full color; a pulse moves it toward PULSE_DEPTH and back
        self.setFixedSize(size, size)

    def paintEvent(self, _event: QPaintEvent) -> None:
        filled, color_key, _period = DOT_STYLES.get(self.state, DOT_STYLES["idle"])
        color = QColor(self._dots.colors()[color_key])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(1 - self.fade)
        center = QPointF(self.width() / 2, self.height() / 2)
        radius = self.width() / 2 - .25
        if filled:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
        else:
            painter.setPen(QPen(color, RING_WIDTH))
            radius -= RING_WIDTH / 2
        painter.drawEllipse(center, radius, radius)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._dots.sync()

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self._dots.sync()


class SessionDots(QObject):
    """Every status dot in the window and the one timer that pulses them."""

    def __init__(self, colors: Callable[[], dict[str, str]], parent: QObject | None = None) -> None:
        """colors returns the current theme colors; the dots read them each time they paint."""
        super().__init__(parent)
        self.colors = colors
        self.motion_enabled = motion_enabled()
        self._periods: dict[SessionDot, float] = {}  # pulsing dots and the seconds one pulse takes
        self._timer = QTimer(self)
        self._timer.setInterval(PULSE_INTERVAL_MS)
        self._timer.timeout.connect(self._pulse)

    def make_dot(self, size: int) -> SessionDot:
        dot = SessionDot(self, size)
        dot.destroyed.connect(lambda: self._forget(dot))  # also when Qt deletes it together with its list
        return dot

    def _forget(self, dot: SessionDot) -> None:
        self._periods.pop(dot, None)
        if isValid(self._timer):  # the window's own teardown deletes the timer too
            self.sync()

    def set_state(self, dot: SessionDot, state: str) -> None:
        """Show a session state on the dot and pulse it while that state calls for it."""
        period = DOT_STYLES.get(state, DOT_STYLES["idle"])[2]
        if period and self.motion_enabled:
            self._periods[dot] = period
        else:
            self._periods.pop(dot, None)
        dot.state, dot.fade = state, 0.0
        dot.update()
        self.sync()

    def discard(self, dot: SessionDot) -> None:
        """Forget a dot that is going away."""
        self._periods.pop(dot, None)
        self.sync()

    @property
    def pulsing(self) -> bool:
        """True while the timer runs, which is while a pulsing dot is in view."""
        return self._timer.isActive()

    def _pulses_in_view(self) -> list[tuple[SessionDot, float]]:
        # A dot scrolled out of the body is shown but has nothing to paint.
        return [(dot, period) for dot, period in self._periods.items()
                if dot.isVisible() and not dot.visibleRegion().isEmpty()]

    def sync(self) -> None:
        """Run the timer only while a pulsing dot is in view. Call it after dots moved: a scroll, a new layout."""
        needed = bool(self._pulses_in_view())
        if needed and not self._timer.isActive():
            self._timer.start()
        elif not needed and self._timer.isActive():
            self._timer.stop()

    def _pulse(self) -> None:
        in_view = self._pulses_in_view()
        if not in_view:
            self._timer.stop()
            return
        now = time.monotonic()
        for dot, period in in_view:
            dot.fade = round((1 - math.cos(2 * math.pi * now / period)) / 2 * PULSE_DEPTH, 2)
            dot.update()
