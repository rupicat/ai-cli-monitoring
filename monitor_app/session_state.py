"""Apply shared session record rules."""
from __future__ import annotations

import math
import re
from typing import Any

SESSION_TTL_SECONDS = 24 * 60 * 60
WORKING_STALE_SECONDS = 2 * 60 * 60
SUBAGENT_COMPLETION_SECONDS = 30 * 60


_TAG_BLOCK = re.compile(r"<([A-Za-z][\w-]*)[^>]*>.*?</\1>", re.DOTALL)
_TAG = re.compile(r"</?[A-Za-z][\w-]*[^>]*>")


def clean_prompt(payload: dict) -> str:
    """User's own words only: drop blocks like <system-reminder>…</system-reminder> the app adds."""
    raw = payload.get("prompt")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = " ".join(_TAG.sub(" ", _TAG_BLOCK.sub(" ", raw)).split())
    if not text:
        return ""
    return text[:30] + "…" if len(text) > 30 else text


def number_or_default(value: int | float | str | None, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def acknowledge_completion(sessions: dict, session_id: str | None, through: float) -> bool:
    """Clear the selected completion, or all completed sessions for a service."""
    entries = sessions.values() if session_id is None else (sessions.get(session_id),)
    changed = False
    for entry in entries:
        if (isinstance(entry, dict) and entry.get("state") == "done" and entry.get("unread_done")
                and number_or_default(entry.get("updated_at")) <= through):
            entry["unread_done"] = False
            changed = True
    return changed


def prune_sessions_by_age(sessions: dict[str, Any], now: float, *,
                          pinned: tuple[str, ...] = (), parent_key: str = "") -> dict[str, dict[str, Any]]:
    """Keep recent and pinned records with their recorded ancestors."""
    kept: dict[str, dict[str, Any]] = {}
    for key, value in sessions.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            continue
        try:
            updated_at = float(value.get("updated_at", 0.0))
        except (TypeError, ValueError):
            continue
        if key in pinned or now - updated_at <= SESSION_TTL_SECONDS:
            kept[key] = dict(value)
    if parent_key:
        parents = [entry.get(parent_key) for entry in kept.values()]
        while parents:
            parent_id = parents.pop()
            if not isinstance(parent_id, str) or not parent_id or parent_id in kept:
                continue
            parent = sessions.get(parent_id)
            if isinstance(parent, dict):
                kept[parent_id] = dict(parent)
                parents.append(parent.get(parent_key))
    return kept
