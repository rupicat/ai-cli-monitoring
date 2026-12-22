"""Calculate where the monitor window and its popups go: first position and width, work-area fit and automatic height."""
from __future__ import annotations

from dataclasses import dataclass

from monitor_app.monitor_preferences import MIN_WINDOW_HEIGHT, MIN_WINDOW_WIDTH, Preferences


def initial_position(prefs: Preferences, size: tuple[int, int], virtual_screen: tuple[int, int, int, int], fallback: tuple[int, int]) -> tuple[int, int]:
    """Saved position if the window's top strip is still on a monitor area, else the default position."""
    if prefs.window_x is None or prefs.window_y is None:
        return fallback
    left, top, screen_w, screen_h = virtual_screen
    x, y = prefs.window_x, prefs.window_y
    width, _height = size
    if x + width - 40 < left or x + 40 > left + screen_w or y < top or y + 30 > top + screen_h:
        return fallback
    return x, y


def popup_position(anchor: tuple[int, int], size: tuple[int, int], work: tuple[int, int, int, int]) -> tuple[int, int]:
    x, y = anchor
    width, height = size
    left, top, right, bottom = work
    return max(left, min(x, right - width)), max(top, min(y, bottom - height))


@dataclass(frozen=True)
class FittedHeight:
    body_height: int  # visible height of the scrolled body
    top: int  # window y that keeps the body inside the work area
    scrolling: bool  # the body is taller than the space it gets

    def window_height(self, chrome: int) -> int:
        return chrome + self.body_height


def fit_height(content_height: int, chrome: int, window_y: int, work_top: int, work_bottom: int,
               requested_height: int | None) -> FittedHeight:
    """Fit the body to its content, the height the user chose and the work area.

    chrome is the window height outside the scrolled body; requested_height is the whole window height
    the user set by resizing, or None for automatic height.
    """
    minimum_view = max(1, min(MIN_WINDOW_HEIGHT - chrome, work_bottom - work_top - chrome))
    top = max(work_top, window_y)
    available = max(minimum_view, work_bottom - top - chrome)
    requested = max(1, requested_height - chrome) if requested_height is not None else None
    wanted = requested or content_height
    body_height = min(wanted, available)
    top = min(top, work_bottom - chrome - min(body_height, minimum_view))
    return FittedHeight(body_height, top, min(available, wanted) < content_height)


def visible_x(x: int, width: int, work_left: int, work_right: int) -> int:
    """Bring a window whose grab area left the work area back to its right edge."""
    if x + width - 40 < work_left or x + 40 > work_right:
        return max(work_left, work_right - width - 30)
    return x


WorkArea = tuple[int, int, int, int]  # left, top, right, bottom of one display, without taskbar, menu bar and Dock
INITIAL_WINDOW_HEIGHT = 83  # height before the first fit to the content


def initial_geometry(prefs: Preferences, work_areas: tuple[WorkArea, ...], *, demo: bool) -> tuple[int, int, int]:
    """Window x, y and width at start. work_areas lists the primary display first.

    The demo neither uses nor saves a position, so it does not land on the real monitor.
    """
    height = INITIAL_WINDOW_HEIGHT
    width = MIN_WINDOW_WIDTH
    left, top, right, bottom = work_areas[0]
    if not demo:
        saved = (prefs.window_x, prefs.window_y)
        for area in work_areas:
            area_left, area_top, area_right, area_bottom = area
            limit = min(prefs.window_width, max(MIN_WINDOW_WIDTH, area_right - area_left))
            bounds = (area_left, area_top, area_right - area_left, area_bottom - area_top)
            fallback = (max(area_left, area_right - limit - 30), min(area_top + 140, max(area_top, area_bottom - height)))
            if initial_position(prefs, (limit, height), bounds, fallback) == saved:
                left, top, right, bottom = area
                break
        width = min(prefs.window_width, max(MIN_WINDOW_WIDTH, right - left))
    default = (max(left, right - width - 30), min(top + 140, max(top, bottom - height)))
    if demo:
        return (*default, width)
    return (*initial_position(prefs, (width, height), (left, top, right - left, bottom - top), default), width)


def nearest_work_area(x: float, y: float, work_areas: tuple[WorkArea, ...]) -> WorkArea:
    """The display work area that holds the point, or the closest one."""
    def distance(area: WorkArea) -> float:
        left, top, right, bottom = area
        return max(left - x, x - right, 0) ** 2 + max(top - y, y - bottom, 0) ** 2

    return min(work_areas, key=distance)
