"""Calculate snapping and alignment for independently movable service windows."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

SERVICE_IDS = ("claude", "antigravity", "codex")
Rect = tuple[int, int, int, int]  # left, top, width and height
_AXES = ("horizontal", "vertical")


@dataclass(frozen=True)
class DockLink:
    """Place second on the right of first, or below first."""

    first: str
    second: str
    axis: str


def linked_group(links: tuple[DockLink, ...], service: str) -> set[str]:
    found = {service}
    pending = [service]
    while pending:
        current = pending.pop()
        for link in links:
            if current == link.first:
                neighbor = link.second
            elif current == link.second:
                neighbor = link.first
            else:
                continue
            if neighbor not in found:
                found.add(neighbor)
                pending.append(neighbor)
    return found


def normalize_links(raw: object) -> tuple[DockLink, ...]:
    """Keep valid, acyclic service-window links in their stored order."""
    if not isinstance(raw, (list, tuple)):
        return ()
    links: tuple[DockLink, ...] = ()
    for item in raw:
        if isinstance(item, DockLink):
            link = item
        elif isinstance(item, Mapping):
            link = DockLink(item.get("first"), item.get("second"), item.get("axis"))
        elif isinstance(item, (list, tuple)) and len(item) == 3:
            link = DockLink(*item)
        else:
            continue
        if (link.first in SERVICE_IDS and link.second in SERVICE_IDS and link.axis in _AXES
                and link.second not in linked_group(links, link.first)):
            links += (link,)
        if len(links) == len(SERVICE_IDS) - 1:
            break
    return links


def align_linked(rectangles: Mapping[str, Rect], links: tuple[DockLink, ...], anchor: str) -> dict[str, Rect]:
    """Reflow the anchor's attached neighbors after a move, resize or restore."""
    aligned = dict(rectangles)
    if anchor not in aligned:
        return aligned
    placed = {anchor}
    pending = [anchor]
    while pending:
        current = pending.pop()
        x, y, width, height = aligned[current]
        for link in links:
            if current == link.first:
                neighbor, forward = link.second, True
            elif current == link.second:
                neighbor, forward = link.first, False
            else:
                continue
            if neighbor in placed or neighbor not in aligned:
                continue
            _, _, neighbor_width, neighbor_height = aligned[neighbor]
            if link.axis == "horizontal":
                position = (x + (width if forward else -neighbor_width), y)
            else:
                position = (x, y + (height if forward else -neighbor_height))
            aligned[neighbor] = (*position, neighbor_width, neighbor_height)
            placed.add(neighbor)
            pending.append(neighbor)
    return aligned


def _share_beside(others: Sequence[int], room: int) -> int:
    """The most one window can take: an equal share of the room, plus what smaller windows leave unused."""
    count = len(others) + 1
    for height in sorted(others):
        share = room // count
        if height > share:
            return share
        room -= height
        count -= 1
    return room


def stack_limits(wanted: Sequence[int], room: int, *, minimum: int, resized: int | None = None) -> list[int]:
    """Tallest height for each stacked window, listed from top to bottom, so that the stack fits the room.

    The window the user is resizing goes first: windows above it keep their height, windows below shrink to the minimum.
    """
    if resized is None:
        return [_share_beside([*wanted[:index], *wanted[index + 1:]], room) for index in range(len(wanted))]
    above, below = list(wanted[:resized]), wanted[resized + 1:]
    room -= sum(above)
    limit = max(minimum, room - sum(min(height, minimum) for height in below))
    room -= min(wanted[resized], limit)
    return [*above, limit, *stack_limits(below, room, minimum=minimum)]


def _overlap(first: Rect, second: Rect) -> bool:
    x, y, w, h = first
    other_x, other_y, other_w, other_h = second
    return (x < other_x + other_w and other_x < x + w
            and y < other_y + other_h and other_y < y + h)


def _snap_candidates(moved: str, stationary: str, rectangles: Mapping[str, Rect], threshold: int):
    x, y, w, h = rectangles[moved]
    other_x, other_y, other_w, other_h = rectangles[stationary]
    if y < other_y + other_h and other_y < y + h:
        for dx, first, second in (
            (other_x - (x + w), moved, stationary),
            (other_x + other_w - x, stationary, moved),
        ):
            dy = other_y - y
            if abs(dx) <= threshold:
                yield (abs(dx), abs(dy)), dx, dy, DockLink(first, second, "horizontal")
    if x < other_x + other_w and other_x < x + w:
        for dy, first, second in (
            (other_y - (y + h), moved, stationary),
            (other_y + other_h - y, stationary, moved),
        ):
            dx = other_x - x
            if abs(dy) <= threshold:
                yield (abs(dy), abs(dx)), dx, dy, DockLink(first, second, "vertical")


def snap_group(rectangles: Mapping[str, Rect], links: tuple[DockLink, ...], service: str,
               *, threshold: int = 18) -> tuple[dict[str, Rect], tuple[DockLink, ...]]:
    """Snap a moving group to the nearest eligible edge of a stationary window."""
    original = dict(rectangles)
    moving = linked_group(links, service)
    stationary = [name for name in rectangles if name not in moving]
    candidates = [candidate for moved in rectangles if moved in moving for still in stationary
                  for candidate in _snap_candidates(moved, still, rectangles, threshold)]
    for _distance, dx, dy, link in sorted(candidates, key=lambda candidate: candidate[0]):
        aligned = {
            name: (x + dx, y + dy, w, h) if name in moving else (x, y, w, h)
            for name, (x, y, w, h) in original.items()
        }
        if not any(_overlap(aligned[moved], aligned[still])
                   for moved in aligned if moved in moving for still in stationary):
            return aligned, (*links, link)
    return original, links
