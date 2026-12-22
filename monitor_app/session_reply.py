"""Keep and fit short previews from a session's public messages."""
from __future__ import annotations

from collections.abc import Callable
import re


_MAX_REPLY_LENGTH = 220
_LINE_PREFIX = re.compile(r"(?m)^\s{0,3}(?:(?:#{1,6}|>|[-*+]|\d+[.)])[ \t]+)+")
_TERMINAL_CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def make_reply_preview(reply: object) -> str:
    if not isinstance(reply, str):
        return ""
    raw = reply.strip()
    text = " ".join(_LINE_PREFIX.sub("", _TERMINAL_CONTROL.sub("", raw[:2048])).split())
    if len(text) > _MAX_REPLY_LENGTH or len(raw) > 2048:
        return text[:_MAX_REPLY_LENGTH].rstrip(" …") + "…" if text else ""
    return text


def make_start_preview(message: object) -> str:
    """Keep the first visible sentence of a progress message."""
    return re.split(r"(?<=[.!?。！？])\s+", make_reply_preview(message), maxsplit=1)[0]


def fit_reply_preview(preview: str, width: int, measure: Callable[[str], int]) -> str:
    """Fit up to two lines at the current label width."""
    if measure(preview) <= width:
        return preview
    if measure("…") > width:
        return ""
    first_end = _fitting_length(preview, width, measure)
    first_space = preview.rfind(" ", 0, first_end + 1)
    first_end = first_space if first_space > 0 else first_end
    first = preview[:first_end].rstrip()
    remainder = preview[first_end:].lstrip()
    if measure(remainder) > width:
        end = _fitting_length(remainder, width - measure("…"), measure)
        remainder = remainder[:end].rstrip(" …") + "…"
    return f"{first}\n{remainder}" if first else remainder


def _fitting_length(text: str, width: int, measure: Callable[[str], int]) -> int:
    left, right = 0, len(text)
    while left < right:
        middle = (left + right + 1) // 2
        if measure(text[:middle]) <= width:
            left = middle
        else:
            right = middle - 1
    return left
