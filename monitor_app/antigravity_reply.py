"""Read public Antigravity previews from a bounded session transcript tail."""
from __future__ import annotations

import json
from pathlib import Path
import time

from monitor_app.session_reply import make_reply_preview, make_start_preview

TRANSCRIPT_TAIL_BYTES = 128 * 1024
TRANSCRIPT_RETRY_SECONDS = 0.04


def _tail_lines(path: Path, *, allow_partial: bool = False) -> list[bytes]:
    try:
        if not path.is_file():
            return []
        with path.open("rb") as transcript:
            end = transcript.seek(0, 2)
            start = max(0, end - TRANSCRIPT_TAIL_BYTES)
            transcript.seek(start)
            tail = transcript.read(TRANSCRIPT_TAIL_BYTES)
    except OSError:
        return []
    lines = tail.split(b"\n")
    if not allow_partial and lines[-1]:
        return []
    return lines[int(start > 0):-1]


def _read_tail(path: Path, step_floor: int) -> str:
    for line in reversed(_tail_lines(path)):
        if not line.strip():
            continue
        try:
            step = json.loads(line)
        except (ValueError, RecursionError):
            return ""
        if not isinstance(step, dict):
            return ""
        step_type = step.get("type")
        if step_type == "USER_INPUT":
            return ""
        if step_type != "PLANNER_RESPONSE":
            continue
        index = step.get("step_index")
        if (type(index) is not int or index < step_floor or step.get("source") != "MODEL"
                or step.get("status") != "DONE" or step.get("tool_calls")):
            return ""
        return make_reply_preview(step.get("content"))
    return ""


def _transcript_path(value: object) -> Path | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        path = Path(value).expanduser()
    except (RuntimeError, ValueError):
        return None
    return path if path.is_absolute() else None


def read_start_progress(
    transcript_path: object, first_step: int, *, before_step: int | None = None,
) -> tuple[int | None, str]:
    """Find the first public model message, given a known invocation and user-input boundary."""
    path = _transcript_path(transcript_path)
    if path is None:
        return None, ""
    preview = ""
    reached_start = False
    for line in reversed(_tail_lines(path, allow_partial=True)):
        if not line.strip():
            continue
        try:
            step = json.loads(line)
        except (ValueError, RecursionError):
            return None, ""
        if not isinstance(step, dict):
            return None, ""
        index = step.get("step_index")
        if type(index) is not int:
            continue
        if before_step is not None and index >= before_step:
            continue
        if step.get("type") == "USER_INPUT" and step.get("source") == "USER_EXPLICIT":
            return index, preview
        if index < first_step:
            reached_start = True
            continue
        if index == first_step:
            reached_start = True
        if (step.get("type") == "PLANNER_RESPONSE" and step.get("source") == "MODEL"
                and step.get("status") == "DONE"):
            # A planner step can publish text alongside a tool call. Only read its text field.
            public_text = make_start_preview(step.get("content"))
            if public_text:
                preview = public_text
    return None, preview if reached_start else ""


def read_latest_error_step(transcript_path: object) -> int | None:
    """Read the latest published error index to reject late terminal hooks."""
    path = _transcript_path(transcript_path)
    if path is None:
        return None
    for line in reversed(_tail_lines(path, allow_partial=True)):
        if b'"ERROR_MESSAGE"' not in line:
            continue
        try:
            step = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(step, dict) and step.get("type") == "ERROR_MESSAGE":
            index = step.get("step_index")
            return index if type(index) is int else None
    return None


def read_final_reply(transcript_path: object, step_floor: int) -> str:
    """Try one bounded reread if Antigravity has yet to flush the final record."""
    path = _transcript_path(transcript_path)
    if path is None:
        return ""
    preview = _read_tail(path, step_floor)
    if preview:
        return preview
    time.sleep(TRANSCRIPT_RETRY_SECONDS)
    return _read_tail(path, step_floor)
