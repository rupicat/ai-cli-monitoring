"""Keep attached service windows aligned and save the user's placement."""
from __future__ import annotations

from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QEvent, QObject, QTimer, Signal

from monitor_app.monitor_preferences import MIN_WINDOW_HEIGHT
from monitor_app.qt.window_frame import WindowFrame, work_areas
from monitor_app.window_docking import DockLink, Rect, align_linked, linked_group, snap_group, stack_limits
from monitor_app.window_geometry import nearest_work_area, popup_position


class WindowDockController(QObject):
    links_changed = Signal()

    def __init__(self, frames: dict[str, WindowFrame], links: tuple[DockLink, ...],
                 save: Callable[[dict], None], *, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.frames, self.links, self._save = frames, links, save
        self._active = True
        self._adjusting = False
        self._dragging: str | None = None
        self._detach_drag = False
        self._detached_during_drag = False
        self._resized: str | None = None
        self._reflow = QTimer(self)
        self._reflow.setSingleShot(True)
        self._reflow.timeout.connect(self._fit_after_resize)
        for service, frame in frames.items():
            frame.installEventFilter(self)
            frame.drag_started.connect(partial(self._start_drag, service))
            frame.drag_moved.connect(partial(self._move_drag, service))
            frame.drag_ended.connect(partial(self._end_drag, service))
            frame.resize_moved.connect(partial(self._schedule_reflow, service))
            frame.placed.connect(partial(self._placed, service))

    def set_active(self, active: bool) -> None:
        self._active = active
        if not active:
            self._reflow.stop()
            self._dragging = None

    def linked(self, service: str) -> bool:
        return any(service in (link.first, link.second) for link in self.links)

    def detach(self, service: str) -> None:
        if self._unlink(service):
            self.save_placement()

    def _unlink(self, service: str) -> bool:
        links = tuple(link for link in self.links if service not in (link.first, link.second))
        if links == self.links:
            return False
        self.links = links
        self.restore()
        self.links_changed.emit()
        return True

    def _rectangles(self) -> dict[str, Rect]:
        return {service: frame.layout_geometry() for service, frame in self.frames.items()}

    def _move(self, rectangles: dict[str, Rect]) -> None:
        for service, (left, top, _width, _height) in rectangles.items():
            frame = self.frames[service]
            if (frame.x(), frame.y()) != (left, top):
                frame.move(left, top)

    def restore(self) -> None:
        if not self._active:
            return
        pending = set(self.frames)
        for service in self.frames:
            if service in pending:
                pending -= linked_group(self.links, service)
                self._fit_group(service)

    def _connect_borders(self, group: set[str]) -> None:
        above = {link.second: self.frames[link.first] for link in self.links if link.axis == "vertical"}
        for service in group:
            self.frames[service].docked_above = above.get(service)

    def _stack(self, anchor: str) -> list[str]:
        """The anchor group's windows that stand above or below each other, from top to bottom."""
        group = linked_group(self.links, anchor)
        stacked = {service for link in self.links if link.axis == "vertical" and link.first in group
                   for service in (link.first, link.second)}
        return sorted(stacked, key=lambda service: self.frames[service].y())

    def _fit_stack(self, stack: list[str], area: tuple[int, int, int, int], resized: str | None) -> None:
        """Fit the stack between its top and the bottom of the screen."""
        frames = [self.frames[service] for service in stack]
        wanted = [frame.wanted_height() for frame in frames]
        index = stack.index(resized) if resized in stack else None
        if index is not None:
            wanted[:index] = [frame.layout_geometry()[3] for frame in frames[:index]]
        top = max(area[1], frames[0].y())
        # With less room than the minimum heights need, the whole stack moves up instead.
        room = min(area[3] - area[1], max(area[3] - top, sum(min(height, MIN_WINDOW_HEIGHT) for height in wanted)))
        for frame, limit in zip(frames, stack_limits(wanted, room, minimum=MIN_WINDOW_HEIGHT, resized=index)):
            frame.move(frame.x(), top)
            frame.set_dock_height_limit(limit)
            top += frame.layout_geometry()[3]

    def _fit_group(self, anchor: str, *, resized: bool = False) -> None:
        """Align and fit the anchor's group. resized: the user is changing the anchor's height."""
        group = linked_group(self.links, anchor)
        areas = work_areas()
        self._adjusting = True
        try:
            x, y, width, _ = self.frames[anchor].layout_geometry()
            area = nearest_work_area(x + width / 2, y + 15, areas)
            self._connect_borders(group)
            self._move(align_linked(self._rectangles(), self.links, anchor))
            stack = self._stack(anchor)
            if stack:
                self._fit_stack(stack, area, anchor if resized else None)
                anchor = stack[0]
                self._move(align_linked(self._rectangles(), self.links, anchor))
            for service in group.difference(stack):
                # A window beside the stack may fill the screen below its own top.
                room = area[3] - max(area[1], self.frames[service].y())
                self.frames[service].set_dock_height_limit(max(MIN_WINDOW_HEIGHT, room) if stack else None)
            rectangles = align_linked(self._rectangles(), self.links, anchor)
            if len(group) > 1:
                rectangles = self._keep_titles_visible(rectangles, group, area, bool(stack))
            inaccessible = {service for service in group if not self._title_visible(rectangles[service], areas)}
            for service in inaccessible:
                left, top, width, height = rectangles[service]
                work = nearest_work_area(left + width / 2, top + 15, areas)
                rectangles[service] = (*popup_position((left, top), (width, height), work), width, height)
            self._move(rectangles)
        finally:
            self._adjusting = False
        if inaccessible and len(group) > 1:
            self.links = tuple(link for link in self.links if inaccessible.isdisjoint((link.first, link.second)))
            self.links_changed.emit()
            self.restore()

    @staticmethod
    def _title_visible(rectangle: Rect, areas: tuple[tuple[int, int, int, int], ...]) -> bool:
        x, y, width, _ = rectangle
        return any(left <= x + min(40, width // 2) < right and top <= y <= bottom - 32
                   for left, top, right, bottom in areas)

    @staticmethod
    def _keep_titles_visible(rectangles: dict[str, Rect], group: set[str],
                             area: tuple[int, int, int, int], vertical: bool) -> dict[str, Rect]:
        group_rects = [rectangles[service] for service in group]
        left = min(rect[0] for rect in group_rects)
        top = min(rect[1] for rect in group_rects)
        width = max(x + w for x, _, w, _ in group_rects) - left
        height = max(y + h for _, y, _, h in group_rects) - top
        x, y = popup_position((left, top), (width, height if vertical else 32), area)
        areas = work_areas()
        # Horizontal groups may legitimately span monitors. Clamp them only if a toolbar leaves every display.
        if not vertical and all(WindowDockController._title_visible(rect, areas) for rect in group_rects):
            return rectangles
        return {service: (gx + x - left, gy + y - top, w, h) if service in group else (gx, gy, w, h)
                for service, (gx, gy, w, h) in rectangles.items()}

    def _start_drag(self, service: str, detach: bool) -> None:
        if self._active:
            self._dragging, self._detach_drag = service, detach
            self._detached_during_drag = False

    def _move_drag(self, service: str) -> None:
        if self._dragging != service:
            return
        if self._detach_drag and not self._detached_during_drag:
            self._detached_during_drag = self._unlink(service)
        self._move(align_linked(self._rectangles(), self.links, service))

    def _end_drag(self, service: str, moved: bool) -> None:
        if self._dragging != service:
            return
        self._dragging = None
        if not moved:
            if self._detached_during_drag:
                self.save_placement()
            return
        if not self._detach_drag:
            group = linked_group(self.links, service)
            rectangles = {key: rect for key, rect in self._rectangles().items()
                          if key in group or self.frames[key].isVisible()}
            aligned, links = snap_group(rectangles, self.links, service)
            if links != self.links:
                self.links = links
                self._move(aligned)
                self.links_changed.emit()
        self._fit_group(service)
        self.save_placement()

    def _placed(self, service: str, changes: dict) -> None:
        if self._active and self._dragging is None:
            resized = "window_height" in changes
            self._fit_group(service, resized=resized)
            if resized:
                self._keep_stack_heights(service)
            self.save_placement()

    def _keep_stack_heights(self, service: str) -> None:
        """Make the heights a finished resize left in the stack the chosen ones, so no window springs back later."""
        for frame in (self.frames[name] for name in self._stack(service)):
            if frame.requested_height is not None:
                frame.requested_height = min(frame.requested_height, frame.layout_geometry()[3])

    def _schedule_reflow(self, service: str) -> None:
        if self._active and self.linked(service):
            self._resized = service
            self._reflow.start(0)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (self._active and not self._adjusting and self._dragging is None
                and event.type() == QEvent.Type.Resize):
            for service, frame in self.frames.items():
                if frame is watched and self.linked(service):
                    # The frame repairs transient OS sizes. Reflow only for a size the app requested.
                    if event.size().toTuple() != frame.layout_geometry()[2:]:
                        break
                    self._resized = service
                    self._reflow.start(0)
                    break
        return False

    def _fit_after_resize(self) -> None:
        if self._resized is not None and self._dragging is None:
            self._fit_group(self._resized, resized=self.frames[self._resized].resizing_height)

    def save_placement(self) -> None:
        rectangles = {service: (x, y, w, self.frames[service].requested_height or h)
                      for service, (x, y, w, h) in self._rectangles().items()}
        self._save({"split_window_rectangles": rectangles, "split_window_links": self.links})
