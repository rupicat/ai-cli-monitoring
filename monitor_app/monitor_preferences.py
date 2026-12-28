"""Maintain AI CLI Monitor settings on disk."""
from __future__ import annotations

import json
import math
import re
import threading
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from monitor_app.app_storage import data_directory
from monitor_app.completion_sound import normalize_sound_files
from monitor_app.monitor_i18n import DEFAULT_LANGUAGE, normalize_language
from monitor_app.quota_alerts import DEFAULT_QUOTA_WARNING_PERCENT, MAX_QUOTA_WARNING_PERCENT
from monitor_app.window_docking import SERVICE_IDS, DockLink, normalize_links

POLL_SECONDS = 60
MIN_REFRESH_SECONDS = 30
MAX_REFRESH_SECONDS = 3600
MIN_OPACITY = 40
MIN_WINDOW_WIDTH = 304
MIN_WINDOW_HEIGHT = 200
DEFAULT_SESSION_PAGE_SIZE = 6
DEFAULT_TEXT_SCALE = 100
DEFAULT_PET_SCALE = 100
MIN_PET_SCALE, MAX_PET_SCALE = 50, 200
TEXT_SCALES = tuple(range(80, 151, 10))
# What the monitor window saves by itself: where the user put it and what the user pinned. The options leave these alone.
WINDOW_OWNED = ("window_x", "window_y", "window_width", "window_height",
                "pinned_sessions", "ag_pinned_sessions", "gpt_pinned_sessions", "collapsed_usage",
                "split_window_rectangles", "split_window_links", "pet_x", "pet_y")
_SAVING = threading.Lock()  # the screen and the options save from two threads into one file


THEMES = {
    "navy": {"name": "네이비", "bg": "#20283b", "border": "#465275", "text": "#f2f5fd", "muted": "#9eadd0", "track": "#303b53", "accent": "#76d9a2", "low": "#ffb4a8", "action": "#a3c4ff", "claude": "#e3876a"},
    "black": {"name": "블랙", "bg": "#141518", "border": "#414449", "text": "#f5f5f6", "muted": "#b5b9c0", "track": "#31343a", "accent": "#91e2b3", "low": "#ffaca6", "action": "#bad2ff", "claude": "#e3876a"},
    "white": {"name": "화이트", "bg": "#fafbfc", "border": "#d5dde6", "text": "#233045", "muted": "#65768b", "track": "#e5eaf1", "accent": "#1d8056", "low": "#bc4b50", "action": "#2b65b7", "claude": "#c8643f"},
    "cream": {"name": "웜 크림", "bg": "#fff8eb", "border": "#eadac5", "text": "#40372e", "muted": "#766859", "track": "#f0e4d4", "accent": "#24815d", "low": "#b95548", "action": "#8a623a", "claude": "#c8643f"},
    "slate": {"name": "슬레이트 블루", "bg": "#e8f0f7", "border": "#b9ccdd", "text": "#23394d", "muted": "#4b647b", "track": "#cbdce9", "accent": "#186a72", "low": "#b74b58", "action": "#376fa4", "claude": "#c8643f"},
}


@dataclass(frozen=True)
class Preferences:
    theme: str = "navy"
    refresh_seconds: int = POLL_SECONDS
    codex_auto_resume_since: float = 0.0
    antigravity_auto_resume_since: float = 0.0
    opacity: int = 100  # 창 불투명도, 40~100%
    notify_sound: bool = True
    notify_quota_reset: bool = False
    notify_quota_low: bool = False
    quota_warning_percent: int = DEFAULT_QUOTA_WARNING_PERCENT
    window_x: int | None = None  # 마지막 창 위치 (없으면 기본 위치)
    window_y: int | None = None
    pinned_sessions: tuple[str, ...] = ()  # 목록 맨 위에 고정한 Claude 세션 id (고정한 순서)
    ag_pinned_sessions: tuple[str, ...] = ()  # 같은 기능의 Antigravity 대화 id
    gpt_pinned_sessions: tuple[str, ...] = ()
    window_width: int = MIN_WINDOW_WIDTH
    window_height: int | None = None
    session_paging: bool = True
    claude_page_size: int = DEFAULT_SESSION_PAGE_SIZE
    antigravity_page_size: int = DEFAULT_SESSION_PAGE_SIZE
    gpt_page_size: int = DEFAULT_SESSION_PAGE_SIZE
    text_scale: int = DEFAULT_TEXT_SCALE
    sound_files: dict[str, str] = field(default_factory=dict)
    language: str = DEFAULT_LANGUAGE
    show_claude_usage: bool = True
    show_claude_sessions: bool = True
    collapsed_usage: tuple[str, ...] = ()
    show_antigravity_usage: bool = True
    show_antigravity_sessions: bool = True
    show_gpt_usage: bool = True
    show_gpt_sessions: bool = True
    window_auto_height: bool | None = None
    stream_deck_status: bool = False
    window_mode: str = "integrated"
    compact_mode: bool = False
    pet_mode: bool = False
    pet_pack: str = ""
    pet_motion: bool = True
    pet_show_five_hour: bool = True
    pet_show_weekly: bool = True
    pet_scale: int = DEFAULT_PET_SCALE
    pet_x: int | None = None
    pet_y: int | None = None
    split_window_rectangles: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)
    split_window_links: tuple[DockLink, ...] = ()

    @property
    def uses_automatic_height(self) -> bool:
        """Use the saved height for settings files created before the mode was explicit."""
        return self.window_height is None if self.window_auto_height is None else self.window_auto_height


def preferences_path() -> Path:
    return data_directory() / "settings.json"


def normalize_preferences(data: Any) -> Preferences:
    if not isinstance(data, dict):
        return Preferences()
    theme = data.get("theme")
    theme = theme if isinstance(theme, str) and theme in THEMES else "navy"
    def bounded_int(value: Any, fallback: int, low: int, high: int) -> int:
        if isinstance(value, bool):
            return fallback
        try:
            return max(low, min(high, int(value)))
        except (TypeError, ValueError, OverflowError):
            return fallback
    def activation_time(key: str) -> float:
        value = data.get(key, 0)
        if type(value) in (int, float) and 0 < value < 253402300800 and math.isfinite(value):
            return float(value)
        return 0.0
    notify_sound = data.get("notify_sound")
    window_width = data.get("window_width")
    window_height = data.get("window_height")
    window_auto_height = data.get("window_auto_height")
    session_paging = data.get("session_paging")
    if not isinstance(session_paging, bool):
        session_paging = data.get("scroll_sessions") is not True
    def page_size(key: str) -> int:
        value = data.get(key)
        return value if type(value) is int and value > 0 else DEFAULT_SESSION_PAGE_SIZE

    text_scale = data.get("text_scale")
    pack = data.get("pet_pack")
    if not isinstance(pack, str) or not re.fullmatch(r"[0-9a-f]{32}", pack):
        pack = ""
    return Preferences(
        theme=theme,
        language=normalize_language(data.get("language")),
        show_claude_usage=data.get("show_claude_usage") is not False,
        show_claude_sessions=data.get("show_claude_sessions") is not False,
        collapsed_usage=tuple(service for service in ("claude", "antigravity", "codex")
                              if service in _string_list(data.get("collapsed_usage"))),
        show_antigravity_usage=data.get("show_antigravity_usage") is not False,
        show_antigravity_sessions=data.get("show_antigravity_sessions") is not False,
        show_gpt_usage=data.get("show_gpt_usage") is not False,
        show_gpt_sessions=data.get("show_gpt_sessions") is not False,
        codex_auto_resume_since=activation_time("codex_auto_resume_since"),
        antigravity_auto_resume_since=activation_time("antigravity_auto_resume_since"),
        refresh_seconds=bounded_int(data.get("refresh_seconds"), POLL_SECONDS, MIN_REFRESH_SECONDS, MAX_REFRESH_SECONDS),
        opacity=bounded_int(data.get("opacity"), 100, MIN_OPACITY, 100),
        notify_sound=notify_sound if isinstance(notify_sound, bool) else True,
        notify_quota_reset=data.get("notify_quota_reset") is True,
        notify_quota_low=data.get("notify_quota_low") is True,
        quota_warning_percent=bounded_int(data.get("quota_warning_percent"), DEFAULT_QUOTA_WARNING_PERCENT,
                                          0, MAX_QUOTA_WARNING_PERCENT),
        stream_deck_status=data.get("stream_deck_status") is True,
        sound_files=normalize_sound_files(data.get("sound_files")),
        window_x=_optional_int(data.get("window_x")),
        window_y=_optional_int(data.get("window_y")),
        pinned_sessions=_string_list(data.get("pinned_sessions")),
        ag_pinned_sessions=_string_list(data.get("ag_pinned_sessions")),
        gpt_pinned_sessions=_string_list(data.get("gpt_pinned_sessions")),
        window_width=max(MIN_WINDOW_WIDTH, window_width) if type(window_width) is int else MIN_WINDOW_WIDTH,
        window_height=max(MIN_WINDOW_HEIGHT, window_height) if type(window_height) is int else None,
        window_auto_height=window_auto_height if isinstance(window_auto_height, bool) else None,
        window_mode="split" if data.get("window_mode") == "split" else "integrated",
        compact_mode=data.get("compact_mode") is True,
        pet_mode=data.get("pet_mode") is True,
        pet_pack=pack,
        pet_motion=data.get("pet_motion") is not False,
        pet_show_five_hour=data.get("pet_show_five_hour") is not False,
        pet_show_weekly=data.get("pet_show_weekly") is not False,
        pet_scale=bounded_int(data.get("pet_scale"), DEFAULT_PET_SCALE, MIN_PET_SCALE, MAX_PET_SCALE),
        pet_x=_pet_coordinate(data.get("pet_x")),
        pet_y=_pet_coordinate(data.get("pet_y")),
        split_window_rectangles=_split_rectangles(data.get("split_window_rectangles")),
        split_window_links=normalize_links(data.get("split_window_links")),
        session_paging=session_paging,
        claude_page_size=page_size("claude_page_size"),
        antigravity_page_size=page_size("antigravity_page_size"),
        gpt_page_size=page_size("gpt_page_size"),
        text_scale=text_scale if type(text_scale) is int and text_scale in TEXT_SCALES else DEFAULT_TEXT_SCALE,
    )


def _split_rectangles(value: Any) -> dict[str, tuple[int, int, int, int]]:
    """Accept the integer coordinates and sizes saved for known service windows."""
    if not isinstance(value, dict):
        return {}
    rectangles = {}
    for service in SERVICE_IDS:
        stored = value.get(service)
        if (not isinstance(stored, (list, tuple)) or len(stored) != 4
                or any(type(part) is not int or not -(1 << 30) <= part < (1 << 30) for part in stored)):
            continue
        x, y, width, height = stored
        # Qt accepts widget sizes up to QWIDGETSIZE_MAX. Auto-height can fit below the manual minimum.
        rectangles[service] = (x, y, min(16_777_215, max(MIN_WINDOW_WIDTH, width)), min(16_777_215, max(1, height)))
    return rectangles


def _string_list(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(dict.fromkeys(item for item in value if isinstance(item, str) and item))[:20]


def _pet_coordinate(value: Any) -> int | None:
    return value if type(value) is int and -(1 << 30) <= value < (1 << 30) else None


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def load_preferences(path: Path | None = None) -> Preferences:
    target = path or preferences_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Preferences()
    return normalize_preferences(data)


def _write(prefs: Preferences, path: Path | None) -> None:
    target = path or preferences_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(prefs), ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)


def save_preferences(prefs: Preferences, path: Path | None = None) -> None:
    with _SAVING:
        _write(prefs, path)


def update_preferences(changes: dict[str, Any], path: Path | None = None) -> Preferences:
    """Change only the named settings in the file and return what it holds now.

    The window and the options save from two threads; each names its own settings, so neither undoes the other.
    """
    with _SAVING:
        updated = replace(load_preferences(path), **changes)
        _write(updated, path)
    return updated
