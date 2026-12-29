"""Present the desktop pet and the latest per-service session summaries."""
from __future__ import annotations

import sys
from collections import Counter

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBitmap, QColor, QIcon, QImage, QMovie, QPainter, QPen, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from monitor_app.monitor_i18n import text
from monitor_app.pet_pack import DEFAULT_ART, PetPack, default_pack, image_buffer, load_pack
from monitor_app.qt.theme import set_look, text_pixels
from monitor_app.qt.window_frame import work_areas
from monitor_app.session_display import mix_color
from monitor_app.session_tree import SessionRow
from monitor_app.window_geometry import nearest_work_area, popup_position

SERVICES = ("Claude", "GPT", "Antigravity")
PRIORITY = ("approval_required", "waiting", "working", "error", "done",
            "quota_exhausted", "rate_limited", "resume_check", "idle")
PET_STATES = {"approval_required": "attention", "waiting": "attention",
              "working": "working", "done": "completed"}
IMAGE_SIZE = QSize(112, 136)
GAP = 8
STATUS_GAP = 5
STATUS_KEYS = {
    "approval_required": "pet.approval", "waiting": "session.folder_waiting",
    "working": "session.compact_working", "error": "session.compact_error", "done": "session.compact_done",
}
PILL_STATUS_KEYS = {**STATUS_KEYS, "quota_exhausted": "pet.quota_exhausted", "resume_check": "pet.resume_check"}


def service_summary(rows: tuple[SessionRow, ...], language: str) -> tuple[str, str]:
    unique: dict[str, str] = {}
    for row in rows:
        if not row.session_id or row.is_internal:
            continue
        state = row.idle_reason if row.state == "idle" and row.idle_reason in PRIORITY else row.state
        if state in PRIORITY and PRIORITY.index(state) < PRIORITY.index(unique.get(row.session_id, "idle")):
            unique[row.session_id] = state
    counts = Counter(unique.values())
    state = next((key for key in PRIORITY if counts[key]), "idle")
    return state, text(language, STATUS_KEYS.get(state, f"session.{state}"), count=counts[state])


def status_color(state: str, colors: dict[str, str]) -> str:
    return {"working": colors["accent"], "done": colors["action"], "idle": colors["muted"],
            "approval_required": "#ed79a3", "waiting": "#ed79a3"}.get(state, colors["low"])


class StatusDot(QWidget):
    def __init__(self, diameter: int = 9) -> None:
        super().__init__()
        self.setFixedSize(diameter, diameter)
        self._color = QColor()
        self._filled = False

    def set_state(self, color: str, *, filled: bool) -> None:
        value = QColor(color)
        if (value, filled) != (self._color, self._filled):
            self._color, self._filled = value, filled
            self.update()

    def paintEvent(self, _event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(self._color, 1.2))
            painter.setBrush(self._color if self._filled else Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(.7, .7, self.width() - 1.4, self.height() - 1.4))


class StatusPill(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.fill, self.edge = QColor(), QColor()

    def paintEvent(self, _event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(self.fill)
            painter.setPen(QPen(self.edge, 1))
            bounds = QRectF(self.rect()).adjusted(.6, .6, -.6, -.6)
            radius = min(15, bounds.height() / 2)
            painter.drawRoundedRect(bounds, radius, radius)


class PetPortrait(QPushButton):
    """Show one pose or animate just the currently visible pose."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("pet_portrait")
        self.setFixedSize(IMAGE_SIZE)
        self.setIconSize(IMAGE_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("QPushButton { background: transparent; border: 2px solid transparent; outline: none; }"
                           'QPushButton[keyboard_focus="yes"]:focus { border-color: #8394b3; border-radius: 8px; }')
        self._art = b""
        self._motion = False
        self._movie: QMovie | None = None
        self._default = QPixmap(str(DEFAULT_ART))
        self._picture = QPixmap()
        self._anchor_size = QSize()
        self._anchor_bounds = QRect()
        self.set_anchor_art(b"")

    def set_anchor_art(self, data: bytes) -> None:
        # Measure the idle frame once per skin, independently of the playing pose.
        image = QImage.fromData(data) if data else self._default.toImage()
        if image.isNull():
            image = self._default.toImage()
        self._anchor_size = image.size()
        self._anchor_bounds = image.rect()
        if image.hasAlphaChannel():
            mask = QBitmap.fromImage(image.createAlphaMask(Qt.ImageConversionFlag.ThresholdDither))
            visible = QRegion(mask).boundingRect()
            if not visible.isEmpty():
                self._anchor_bounds = visible

    def anchor_rect(self) -> QRect:
        if self._anchor_size.isEmpty():
            return self.rect()
        inner = self._anchor_size.scaled(self.iconSize() - QSize(4, 4), Qt.AspectRatioMode.KeepAspectRatio)
        x_scale = inner.width() / self._anchor_size.width()
        y_scale = inner.height() / self._anchor_size.height()
        visible = self._anchor_bounds
        return QRect(
            (self.width() - inner.width()) // 2 + round(visible.x() * x_scale),
            (self.height() - inner.height()) // 2 + round(visible.y() * y_scale),
            max(1, round(visible.width() * x_scale)),
            max(1, round(visible.height() * y_scale)),
        )

    def set_scale(self, percent: int) -> None:
        size = IMAGE_SIZE * (percent / 100)
        if size != self.size():
            self.setFixedSize(size)
            self.setIconSize(size)
            self._draw_frame()

    def _scaled(self, pixmap: QPixmap) -> QPixmap:
        return pixmap.scaled(self.iconSize() - QSize(4, 4), Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.FastTransformation)

    def set_art(self, data: bytes, motion: bool) -> None:
        if (self._art, self._motion) == (data, motion) and not self.icon().isNull():
            return
        self._art, self._motion = data, motion
        if self._movie is not None:
            self._movie.stop()
            self._movie.deleteLater()
            self._movie = None
        if motion and data[8:12] == b"WEBP":
            buffer = image_buffer(data)
            movie = QMovie(buffer, b"webp", self)
            buffer.setParent(movie)
            if movie.isValid() and movie.frameCount() > 1:
                self._movie = movie
                movie.frameChanged.connect(self._draw_frame)
                movie.finished.connect(self._play_if_visible)
                movie.jumpToFrame(0)
                self._play_if_visible()
                return
            movie.deleteLater()
        picture = QPixmap()
        if data:
            picture.loadFromData(data)
        self._picture = picture
        self._draw_frame()

    def _draw_frame(self) -> None:
        picture = self._movie.currentPixmap() if self._movie is not None else self._picture
        self.setIcon(QIcon(self._scaled(self._default if picture.isNull() else picture)))

    def _play_if_visible(self) -> None:
        if self.isVisible() and self._movie is not None:
            self._movie.start()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        keyboard = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                      Qt.FocusReason.ShortcutFocusReason)
        set_look(self, "keyboard_focus", "yes" if keyboard else "no")

    def mousePressEvent(self, event) -> None:
        set_look(self, "keyboard_focus", "no")
        super().mousePressEvent(event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._play_if_visible()

    def hideEvent(self, event) -> None:
        if self._movie is not None:
            self._movie.stop()
        super().hideEvent(event)


class PetWindow(QWidget):
    """A movable compact surface. Clicking the portrait requests the existing detail view."""

    placed = Signal(dict)
    detail_requested = Signal()
    close_requested = Signal()

    def __init__(self) -> None:
        kind = Qt.WindowType.Window if sys.platform == "darwin" else Qt.WindowType.Tool
        super().__init__(None, kind | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setObjectName("pet_window")
        self._origin: tuple[QPoint, QPoint] | None = None
        self._dragged = False
        self._key: str | None = None
        self._pack: PetPack | None = None
        self._rendered: tuple | None = None
        self.portrait = PetPortrait()
        self.portrait.installEventFilter(self)
        self.portrait.clicked.connect(self.detail_requested)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(STATUS_GAP)
        layout.addWidget(self.portrait)
        self._summary = QWidget()
        self._summary.setObjectName("pet_service_status")
        panel = QVBoxLayout(self._summary)
        panel.setContentsMargins(0, 0, 0, 0)
        panel.setSpacing(4)
        panel.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._summary)
        self._rows: list[tuple[StatusPill, QLabel, StatusDot, QLabel]] = []
        for service in SERVICES:
            pill = StatusPill()
            line = QHBoxLayout(pill)
            line.setContentsMargins(12, 5, 8, 5)
            line.setSpacing(8)
            name = QLabel(service)
            name.setObjectName("pet_service")
            state = QLabel()
            state.setTextFormat(Qt.TextFormat.PlainText)
            dot = StatusDot()
            line.addWidget(name)
            line.addWidget(dot)
            line.addWidget(state, 1)
            self._rows.append((pill, name, dot, state))
            panel.addWidget(pill)

    def refresh(self, summaries: tuple, prefs, colors: dict[str, str]) -> None:
        if prefs.pet_pack != self._key:
            self._key = prefs.pet_pack
            self._pack = load_pack(prefs.pet_pack) or default_pack()
            self.portrait.set_anchor_art(self._pack.images["idle"] if self._pack else b"")
            self._rendered = None
        key = (summaries, prefs.language, prefs.theme, prefs.text_scale, prefs.opacity, prefs.pet_motion,
               prefs.pet_scale)
        if key == self._rendered:
            return
        self._rendered = key
        old_size = self.size()
        self.portrait.set_scale(prefs.pet_scale)
        strongest = min((state for state, _ in summaries), key=PRIORITY.index)
        images = self._pack.images if self._pack else {}
        self.portrait.set_art(images.get(PET_STATES.get(strongest, "idle"), images.get("idle", b"")),
                              prefs.pet_motion)
        title = text(prefs.language, "pet.open_detail")
        self.portrait.setAccessibleName(title)
        self.portrait.setToolTip(title)
        self.setWindowTitle(text(prefs.language, "options.pet_mode"))
        self.setWindowOpacity(prefs.opacity / 100)
        size = min(14, text_pixels(9, prefs.text_scale))
        self.setStyleSheet(f"QLabel {{ color: {colors['text']}; font-size: {size}px; }}"
                           "#pet_service { font-weight: 600; }")
        fill = QColor(mix_color(colors["bg"], colors["text"], .07))
        fill.setAlpha(224)
        edge = QColor(mix_color(colors["bg"], colors["text"], .19))
        edge.setAlpha(215)
        for (pill, name, dot, label), (state, caption) in zip(self._rows, summaries, strict=True):
            pill.fill, pill.edge = fill, edge
            pill.update()
            dot.set_state(status_color(state, colors), filled=state != "idle")
            name.ensurePolished()
            label.ensurePolished()
            label.setAccessibleName(caption)
            label.setToolTip(caption)
            displayed = text(prefs.language, PILL_STATUS_KEYS[state]) if state in ("quota_exhausted", "resume_check") else caption
            label.setText(displayed)
        self._fit_summary_width(prefs.language)
        panel_width = 0 if self._summary.isHidden() else STATUS_GAP + self._summary.width()
        self.setFixedWidth(self.portrait.width() + panel_width)
        self.setMinimumHeight(max(self.portrait.height(), self._summary.sizeHint().height()))
        self.adjustSize()
        if self.isVisible() and self.size() != old_size:
            self.place(self.x(), self.y())

    def _fit_summary_width(self, language: str) -> None:
        # Reserve the usual two-digit counts so short updates keep every row aligned.
        captions = [text(language, PILL_STATUS_KEYS.get(state, f"session.{state}"), count=99) for state in PRIORITY]
        captions.extend(label.text() for _, _, _, label in self._rows)
        status_font = self._rows[0][3].fontMetrics()
        status_width = max(map(status_font.horizontalAdvance, captions))
        name_width = max(name.sizeHint().width() for _, name, _, _ in self._rows)
        for _, name, _, label in self._rows:
            name.setFixedWidth(name_width)
            label.setFixedWidth(status_width)
        self._summary.setFixedWidth(max(pill.sizeHint().width() for pill, _, _, _ in self._rows))

    def set_summary_visible(self, visible: bool) -> None:
        self._summary.setVisible(visible)
        panel_width = STATUS_GAP + self._summary.width() if visible else 0
        self.setFixedWidth(self.portrait.width() + panel_width)
        self.adjustSize()
        if visible and self.isVisible():
            self.place(self.x(), self.y())

    def portrait_anchor(self) -> QRect:
        bounds = self.portrait.anchor_rect()
        return QRect(self.portrait.mapToGlobal(bounds.topLeft()), bounds.size())

    def work_area(self) -> tuple[int, int, int, int]:
        center = self.geometry().center()
        return nearest_work_area(center.x(), center.y(), work_areas())

    def place(self, x: int, y: int) -> None:
        point = (x, y)
        area = nearest_work_area(x + self.width() / 2, y + self.height() / 2, work_areas())
        self.move(*popup_position(point, (self.width(), self.height()), area))

    def eventFilter(self, watched, event) -> bool:
        if watched is self.portrait:
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self._origin = event.globalPosition().toPoint(), self.pos()
                self._dragged = False
            elif kind == QEvent.Type.MouseMove and self._origin is not None:
                mouse, position = self._origin
                delta = event.globalPosition().toPoint() - mouse
                if self._dragged or delta.manhattanLength() >= QApplication.startDragDistance():
                    self._dragged = True
                    self.move(position + delta)
                    return True
            elif kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                self._origin = None
                if self._dragged:
                    self._dragged = False
                    self.portrait.setDown(False)
                    self.place(self.x(), self.y())
                    self.placed.emit({"pet_x": self.x(), "pet_y": self.y()})
                    return True
            elif kind in (QEvent.Type.UngrabMouse, QEvent.Type.Hide):
                self._origin = None
                self._dragged = False
        return super().eventFilter(watched, event)

    def closeEvent(self, event) -> None:
        event.ignore()
        self.close_requested.emit()
