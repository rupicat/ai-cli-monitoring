"""Read Claude Code's local session metadata and identify newer idle transitions."""
from __future__ import annotations

from functools import lru_cache
import json
import math
import os
from pathlib import Path
from typing import Any


def claude_live_sessions_path() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser() / "sessions"


@lru_cache(maxsize=64)
def _read_entry(path: Path, stamp: tuple[int, int, int, int]) -> Any:
    with path.open("rb") as stream:
        return json.loads(stream.read(65536))


def _seconds(record: dict[str, Any], key: str) -> float:
    value = record.get(key)
    if type(value) not in (int, float) or not 0 < value < 100_000_000_000_000:
        return 0.0
    return value / 1000


def read_claude_session_metadata(folder: Path) -> dict[str, dict[str, Any]]:
    sessions: dict[str, dict[str, Any]] = {}
    for path in folder.glob("*.json"):
        try:
            stat = path.stat()
            record = _read_entry(path, (stat.st_mtime_ns, stat.st_size, stat.st_dev, stat.st_ino))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(record, dict) or not isinstance(session_id := record.get("sessionId"), str):
            continue
        previous = sessions.get(session_id, {})
        current_event = max(_seconds(record, "statusUpdatedAt"), _seconds(record, "promptedAt"))
        previous_event = max(_seconds(previous, "statusUpdatedAt"), _seconds(previous, "promptedAt"))
        if not previous or current_event > previous_event or (
            current_event == previous_event and record.get("status") != "idle"
        ):
            sessions[session_id] = record
    return sessions


def claude_idle_at(record: dict[str, Any], *, since: float, now: float) -> float | None:
    """Accept an explicit idle state that follows the newest evidence of work."""
    if record.get("status") != "idle":
        return None
    idle_at = _seconds(record, "statusUpdatedAt")
    if math.isfinite(since) and 0 < since < idle_at <= now and idle_at >= _seconds(record, "promptedAt"):
        return idle_at
    return None
