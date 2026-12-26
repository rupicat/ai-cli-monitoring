"""Move and resize the frameless monitor window, report where the user put it and keep it as tall as its scrolled body."""
from __future__ import annotations

import sys
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QGuiApplication, QHideEvent, QMouseEvent, QPainter, QPaintEvent, QResizeEvent
from PySide6.QtWidgets import QFrame, QScrollArea, QSizePolicy, QStyle, QStyleOption, QVBoxLayout, QWidget

from monitor_app.monitor_preferences import MIN_WINDOW_HEIGHT, MIN_WINDOW_WIDTH, Preferences
from monitor_app.window_geometry import (
    INITIAL_WINDOW_HEIGHT,
    WorkArea,
    fit_height,
    initial_geometry,
    nearest_work_area,
    popup_position,
    visible_x,
)

RESIZE_EDGE_SIZE = 4
RESIZE_CORNER_SIZE = 12
# macOS: section bands reach the round window edge, so the corners take over from the side strips.
SIDE_PADDING = 0 if sys.platform == "darwin" else RESIZE_EDGE_SIZE
RESIZE_DIRECTIONS = {  # name -> which way the window grows along x and y
    "left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1),
    "top_left": (-1, -1), "top_right": (1, -1), "bottom_left": (-1, 1), "bottom_right": (1, 1),
}
LEFT_BUTTON = Qt.MouseButton.LeftButton


def work_areas() -> tuple[WorkArea, ...]:
    """Every display's area outside the taskbar, menu bar and Dock, primary display first."""
    areas = (screen.availableGeometry() for screen in QGuiApplication.screens())  # Qt lists the primary one first
    return tuple((area.x(), area.y(), area.x() + area.width(), area.y() + area.height()) for area in areas)


@dataclass(frozen=True)
class ResizeOrigin:
    mouse_x: int
    mouse_y: int
    x: int
    y: int
    width: int
    height: int
    height_preference: int | None


class ResizeGrip(QWidget):
    """An invisible strip or corner over the window edge that resizes the window when dragged."""

    def __init__(self, frame: WindowFrame, name: str) -> None:
        super().__init__(frame)
        self.setObjectName(f"resize_{name}")
        self._frame, self._direction = frame, RESIZE_DIRECTIONS[name]
        self._targets: tuple[tuple[WindowFrame, tuple[int, int]], ...] = ()

    def _resize_targets(self) -> tuple[tuple[WindowFrame, tuple[int, int]], ...]:
        """The border shared with a window docked above sets that window's height, whichever side of it is grabbed."""
        x_direction, y_direction = self._direction
        above = self._frame.docked_above
        if y_direction >= 0 or above is None or not above.isVisible():
            return ((self._frame, self._direction),)
        own = ((self._frame, (x_direction, 0)),) if x_direction else ()
        return (*own, (above, (0, 1)))

    def set_automatic_height(self, automatic: bool) -> None:
        x_direction, y_direction = self._direction
        self.setVisible(not automatic or bool(x_direction))
        if automatic:
            y_direction = 0
        if x_direction and y_direction:
            shape = Qt.CursorShape.SizeFDiagCursor if x_direction == y_direction else Qt.CursorShape.SizeBDiagCursor
        else:
            shape = Qt.CursorShape.SizeHorCursor if x_direction else Qt.CursorShape.SizeVerCursor
        self.setCursor(shape)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == LEFT_BUTTON:
            self._targets = self._resize_targets()
            for frame, _direction in self._targets:
                frame.start_resize(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        for frame, direction in self._targets:
            frame.resize_to(event.globalPosition().toPoint(), direction)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == LEFT_BUTTON:
            for frame, direction in self._targets:
                frame.finish_resize(direction)
            self._targets = ()


class WindowFrame(QWidget):
    """A frameless always-on-top window: header widgets above a scrolled body.

    The window is as tall as the body's content unless the user chose a height or the display is shorter.
    """

    close_requested = Signal()  # the system or the user asked to close the window; the owner decides what happens
    # The user moved or resized the window: the window_x, window_y, window_width and window_height that changed.
    placed = Signal(dict)
    resize_moved = Signal()  # the user is dragging a window edge
    drag_started = Signal(bool)
    drag_moved = Signal()
    drag_ended = Signal(bool)

    def __init__(self, prefs: Preferences, *, demo: bool) -> None:
        """prefs gives the saved place and size. The demo starts at the default place with automatic height."""
        # A tool window stays out of the taskbar. macOS hides tool windows of inactive apps, so it gets a plain one.
        kind = Qt.WindowType.Window if sys.platform == "darwin" else Qt.WindowType.Tool
        super().__init__(None, kind | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setObjectName("monitor_window")
        if sys.platform == "darwin":
            # Leaves the pixels outside the stylesheet's round corners clear.
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._regular_position: QPoint | None = None
        self._automatic_height = demo or prefs.uses_automatic_height
        self.requested_height = None if self._automatic_height else prefs.window_height or MIN_WINDOW_HEIGHT
        self._drag_origin: tuple[QPoint, QPoint] | None = None  # mouse and window position at the press
        self._resize_origin: ResizeOrigin | None = None
        self._dock_height_limit: int | None = None
        self.docked_above: WindowFrame | None = None  # set by the dock controller
        x, y, width = initial_geometry(prefs, work_areas(), demo=demo)
        self._layout_size = width, INITIAL_WINDOW_HEIGHT

        self._holder = QFrame(self)
        self._holder.setObjectName("monitor_holder")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(SIDE_PADDING, RESIZE_EDGE_SIZE, SIDE_PADDING, RESIZE_EDGE_SIZE)
        outer.addWidget(self._holder)
        self._column = QVBoxLayout(self._holder)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(0)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("monitor_scroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # The window height decides the body height, so the layout must not ask for the content's height.
        self.scroll.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        self.scroll.viewport().setAutoFillBackground(False)
        self.body = QWidget()
        self.body.setObjectName("monitor_body")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(0)
        self.body_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.scroll.setWidget(self.body)
        self._column.addWidget(self.scroll, 1)
        self.body.installEventFilter(self)

        names = [name for name in RESIZE_DIRECTIONS if SIDE_PADDING or name not in ("left", "right")]
        self._grips = {name: ResizeGrip(self, name) for name in names}
        for grip in self._grips.values():
            grip.set_automatic_height(self._automatic_height)
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(0)
        self._fit_timer.timeout.connect(self.fit_height)
        self._apply_geometry(x, y, width, INITIAL_WINDOW_HEIGHT)

    def _apply_geometry(self, x: int, y: int, width: int, height: int) -> None:
        self._layout_size = width, height
        if self.geometry().getRect() != (x, y, width, height):
            self.setGeometry(x, y, width, height)

    def layout_geometry(self) -> tuple[int, int, int, int]:
        """The frame position and size requested by the app, before OS DPI adjustments."""
        return self.x(), self.y(), *self._layout_size

    def set_compact_layout(self, prefs: Preferences, *, anchor: tuple[int, int, int, int] | None = None) -> None:
        """Fit the integrated frame on the source window's display and keep its regular placement."""
        if prefs.compact_mode == (self._regular_position is not None):
            return
        if prefs.compact_mode:
            self._regular_position = self.pos()
            width = MIN_WINDOW_WIDTH
            x, y, anchor_width, _ = anchor or self.layout_geometry()
            area = nearest_work_area(x + anchor_width / 2, y + 15, work_areas())
            x, y = popup_position((x, y), (width, INITIAL_WINDOW_HEIGHT), area)
        else:
            position = self._regular_position
            self._regular_position = None
            width = prefs.window_width
            x, y = position.x(), position.y()
        self._apply_geometry(x, y, width, self.layout_geometry()[3])
        self.set_automatic_height(prefs.compact_mode or prefs.uses_automatic_height, prefs.window_height)

    def set_automatic_height(self, automatic: bool, height: int | None) -> None:
        self._resize_origin = None
        self._automatic_height = automatic
        self.requested_height = None if automatic else height or max(MIN_WINDOW_HEIGHT, self.height())
        for grip in self._grips.values():
            grip.set_automatic_height(automatic)
            if self._regular_position is not None:
                grip.hide()
        self.fit_height()

    def add_header(self, widget: QWidget) -> None:
        """Put a widget above the scrolled body, below the headers added before."""
        self._column.insertWidget(self._column.count() - 1, widget)

    def drag_by(self, widget: QWidget) -> None:
        """Let the user move the window by dragging this widget or a child of it that ignores the mouse."""
        widget.installEventFilter(self)

    def work_area(self) -> WorkArea:
        # The toolbar's center keeps a tall, scrolling window on its own display.
        x, y, width, _ = self.layout_geometry()
        return nearest_work_area(x + width / 2, y + 15, work_areas())

    def schedule_fit(self) -> None:
        if not self._fit_timer.isActive():
            self._fit_timer.start()

    def fit_height(self) -> None:
        """Size the window to the body: its content, the height the user chose, and what the display allows."""
        self._fit_timer.stop()
        x, y, frame_width, frame_height = self.layout_geometry()
        if self._drag_origin is not None:
            # A DPI change can deliver a native resize while moving. Keep the drag size
            # and wait for the drop before fitting to the destination work area.
            self._apply_geometry(x, y, frame_width, frame_height)
            return
        chrome = self._chrome_height()
        left, top, right, bottom = self.work_area()
        content_height = self._content_height()
        requested = self.requested_height
        if self._dock_height_limit is not None:
            requested = min(requested if requested is not None else chrome + content_height, self._dock_height_limit)
        fitted = fit_height(content_height, chrome, y, top, bottom, requested)
        policy = Qt.ScrollBarPolicy.ScrollBarAlwaysOn if fitted.scrolling else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        self.scroll.setVerticalScrollBarPolicy(policy)
        if sys.platform == "darwin" and self._resize_origin is None:
            x = visible_x(x, frame_width, left, right)
        self._apply_geometry(x, fitted.top, frame_width, fitted.window_height(chrome))

    def set_dock_height_limit(self, limit: int | None) -> None:
        self._dock_height_limit = limit
        self.fit_height()

    def wanted_height(self) -> int:
        """The height the user chose, or the content's, before the display and docked windows limit it."""
        return self.requested_height or self._chrome_height() + self._content_height()

    @property
    def resizing_height(self) -> bool:
        origin = self._resize_origin
        return origin is not None and self.requested_height != origin.height_preference

    def _chrome_height(self) -> int:
        # The scroll area asks for no height, so the layout's own height is everything around the body.
        outer, width = self.layout(), self._layout_size[0]
        outer.activate()
        return outer.totalHeightForWidth(width) if outer.hasHeightForWidth() else outer.totalSizeHint().height()

    def _content_height(self) -> int:
        # Counted from the window width: a hidden window has not laid out its children yet.
        # Measured without the scrollbar: once the content needs it, the body height no longer follows the content.
        margins = self.layout().contentsMargins()
        borders = self._holder.width() - self._holder.contentsRect().width()
        width = self._layout_size[0] - margins.left() - margins.right() - borders
        layout = self.body_layout
        return layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else layout.totalSizeHint().height()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if watched is self.body:
            if kind == QEvent.Type.LayoutRequest:
                self.schedule_fit()
            return False
        if isinstance(watched, QWidget) and watched.window() is not self:
            return False
        # The second press of a quick pair arrives as a double click; it starts a drag like any press.
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick) and event.button() == LEFT_BUTTON:
            self._drag_origin = (event.globalPosition().toPoint(), self.pos())
            self.drag_started.emit(bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            return True
        if self._drag_origin is None:
            return False
        if kind == QEvent.Type.MouseButtonPress:
            # Another button, for one opening the menu: the menu takes the mouse, so the drag ends here.
            self._finish_drag()
            return False
        if kind == QEvent.Type.MouseMove:
            mouse, start = self._drag_origin
            position = start + event.globalPosition().toPoint() - mouse
            if position != self.pos():
                self.move(position)
                self.drag_moved.emit()
            return True
        if kind == QEvent.Type.MouseButtonRelease and event.button() == LEFT_BUTTON:
            self._finish_drag()
            return True
        return False

    def _finish_drag(self) -> None:
        if self._drag_origin is None:
            return
        start = self._drag_origin[1]
        self._drag_origin = None
        if self.pos() == start:
            self.drag_ended.emit(False)
            return
        self.fit_height()  # may pull the window back into the display; that place is the one to keep
        changes = {"window_x": self.x()} if self.x() != start.x() else {}
        if self.y() != start.y():
            changes["window_y"] = self.y()
        if changes:
            self.placed.emit(changes)
        self.drag_ended.emit(True)

    def start_resize(self, mouse: QPoint) -> None:
        self._resize_origin = ResizeOrigin(mouse.x(), mouse.y(), *self.layout_geometry(), self.requested_height)

    def resize_to(self, mouse: QPoint, direction: tuple[int, int]) -> None:
        origin = self._resize_origin
        if origin is None:
            return
        x_direction, y_direction = direction
        x, y, width, height = self.layout_geometry()
        if x_direction:
            width = max(MIN_WINDOW_WIDTH, origin.width + x_direction * (mouse.x() - origin.mouse_x))
            if x_direction < 0:
                x = origin.x + origin.width - width
        if y_direction and not self._automatic_height:
            delta = mouse.y() - origin.mouse_y
            target = max(MIN_WINDOW_HEIGHT, origin.height + y_direction * delta)
            if y_direction < 0:
                if delta:
                    work_top = self.work_area()[1]
                    target = min(target, max(MIN_WINDOW_HEIGHT, origin.y + origin.height - work_top))
                y = origin.y + origin.height - target if delta else origin.y
            # Back at the starting point, keep the previously saved manual height.
            self.requested_height = target if delta else origin.height_preference
        self._apply_geometry(x, y, width, height)
        self.fit_height()
        self.resize_moved.emit()

    def finish_resize(self, direction: tuple[int, int]) -> None:
        origin = self._resize_origin
        if origin is None:
            return
        self._resize_origin = None
        x_direction, y_direction = direction
        # Only what this resize changed, so a value another copy of the app saved meanwhile stays.
        changes = {}
        width = self._layout_size[0]
        if width != origin.width:
            changes["window_width"] = width
        if self.requested_height != origin.height_preference:
            changes["window_height"] = self.requested_height
        if x_direction < 0 and self.x() != origin.x:
            changes["window_x"] = self.x()
        if y_direction < 0 and not self._automatic_height and self.y() != origin.y:
            changes["window_y"] = self.y()
        if changes:
            self.placed.emit(changes)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        width, height, edge, corner = self.width(), self.height(), RESIZE_EDGE_SIZE, RESIZE_CORNER_SIZE
        places = {
            "left": (0, 0, edge, height), "right": (width - edge, 0, edge, height),
            "top": (0, 0, width, edge), "bottom": (0, height - edge, width, edge),
            "top_left": (0, 0, corner, corner), "top_right": (width - corner, 0, corner, corner),
            "bottom_left": (0, height - corner, corner, corner),
            "bottom_right": (width - corner, height - corner, corner, corner),
        }
        for name, grip in self._grips.items():  # corners come last and end up above the strips
            grip.setGeometry(*places[name])
            grip.raise_()
        if (width, height) != self._layout_size or width != event.oldSize().width():
            self.schedule_fit()  # recover native size changes and reflow text after a width change

    def paintEvent(self, _event: QPaintEvent) -> None:
        # Qt draws a stylesheet background by itself only for opaque windows of the plain widget class.
        option = QStyleOption()
        option.initFrom(self)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option, QPainter(self), self)

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        # A window hidden in the middle of a drag never sees the button come up.
        was_dragging = self._drag_origin is not None
        self._drag_origin = self._resize_origin = None
        if was_dragging:
            self.drag_ended.emit(False)

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()
        self.close_requested.emit()
