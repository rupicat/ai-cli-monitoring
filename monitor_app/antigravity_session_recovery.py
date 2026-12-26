"""Recover recent Antigravity CLI turns from the local summary index and bounded transcript."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import urlsplit
from urllib.request import url2pathname

from monitor_app.antigravity_reply import TRANSCRIPT_TAIL_BYTES
from monitor_app.app_storage import comparable_local_path, file_stamp
from monitor_app.provider_limits import antigravity_limit_reason
from monitor_app.session_reply import make_reply_preview, make_start_preview
from monitor_app.session_state import clean_prompt, number_or_default

_RECENT_LIMIT = 128
_IDLE = "CASCADE_RUN_STATUS_IDLE"
_RUNNING = "CASCADE_RUN_STATUS_RUNNING"
_CANCELED = frozenset({"CANCELED", "CANCELLED"})


def _timestamp(value: str | None) -> float:
    if not value:
        return 0.0
    # SQLite stores Go timestamps, with precision up to nanoseconds.
    normalized = re.sub(r"(\.\d{6})\d+(?=[+-])", r"\1", value.replace("Z", "+00:00"))
    try:
        parsed = datetime.fromisoformat(normalized)
        return parsed.timestamp() if parsed.tzinfo is not None else 0.0
    except (ValueError, OverflowError, OSError):
        return 0.0


def _local_workspaces(value: str):
    try:
        uris = json.loads(value)
        for uri in uris if isinstance(uris, list) else ():
            if isinstance(uri, str) and uri.startswith("file://"):
                parsed = urlsplit(uri)
                prefix = f"//{parsed.netloc}" if parsed.netloc not in ("", "localhost") else ""
                yield url2pathname(prefix + parsed.path)
    except (ValueError, OSError, RecursionError, TypeError):
        return


def _workspace(value: str) -> str:
    return next(_local_workspaces(value), "")


def _latest_turn(path: Path, *, child: bool) -> tuple[dict, dict, str, int, bool, dict]:
    """Read only complete records in the latest user turn, with no cross-turn preview."""
    try:
        with path.open("rb") as stream:
            start = max(0, stream.seek(0, 2) - TRANSCRIPT_TAIL_BYTES)
            stream.seek(start)
            tail = stream.read(TRANSCRIPT_TAIL_BYTES)
    except FileNotFoundError:
        return {}, {}, "", -1, False, {}
    lines = tail.split(b"\n")
    final, failure, progress, last_step = {}, {}, "", -1
    complete = not lines[-1]
    final_allowed = complete
    canceled = False
    turn_model = ""
    for line in reversed(lines[int(start > 0):-1]):
        if not line.strip():
            continue
        try:
            step = json.loads(line)
        except (ValueError, RecursionError):
            return {}, {}, "", -1, False, {}
        index = step.get("step_index") if isinstance(step, dict) else None
        if type(index) is not int:
            return {}, {}, "", -1, False, {}
        if last_step == -1:
            last_step = index
        kind, status = step.get("type"), step.get("status")
        if kind == "USER_INPUT" or (child and index == 0 and kind == "SYSTEM_MESSAGE"):
            if failure and turn_model and not failure.get("model"):
                failure = dict(failure, model=turn_model)
            return step, final, progress, last_step if complete else -1, canceled and not final, failure
        if kind == "PLANNER_RESPONSE":
            if not turn_model and step.get("source") == "MODEL":
                turn_model = step.get("model") or ""
            if step.get("source") == "MODEL" and status == "DONE":
                preview = make_start_preview(step.get("content"))
                progress = preview or progress
                if final_allowed and not step.get("tool_calls"):
                    final = step
            final_allowed = False
        elif kind == "ERROR_MESSAGE" or status == "ERROR" or status in _CANCELED:
            if final_allowed and kind == "ERROR_MESSAGE":
                failure = step
            final_allowed = False
        if status in _CANCELED:
            canceled = True

    # Delegated work starts with a system step rather than an indexed user input.
    # Its start can fall outside the tail when the child produces a large transcript.
    first = {}
    if child and start:
        with path.open("rb") as stream:
            try:
                step = json.loads(stream.readline(64 * 1024))
            except (ValueError, RecursionError):
                step = {}
        if isinstance(step, dict) and step.get("step_index") == 0 and step.get("type") == "SYSTEM_MESSAGE":
            first = step
    return first, final, progress, last_step if complete else -1, canceled and not final, failure


def _entry(root: Path, row: tuple, old: dict, since: float, pending: set[Path] | None, *, source: str) -> dict:
    sid, title, parent, uris, status, busy, modified, input_time, indexed_step, count, killed = row
    updated_at = _timestamp(modified)
    old_updated = number_or_default(old.get("updated_at"))
    missing_reason = old.get("state") == "idle" and old.get("termination_reason") == "ERROR" and not old.get("idle_reason")
    if updated_at < since or (updated_at <= old_updated and not missing_reason):
        return {}
    if old.get("summary_source", source) != source:
        return {}
    path = root / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
    user, final, progress, last_step, canceled, failure = _latest_turn(path, child=bool(parent))
    if pending is not None and not killed and updated_at >= time.time() - 60 and (last_step < 0 or last_step + 1 < count):
        pending.add(path)
    user_step = user.get("step_index", -1)
    user_at = _timestamp(user.get("created_at"))
    indexed_at = _timestamp(input_time)
    # The first prompt can have index -1 in the summary; the transcript then supplies index 0.
    if indexed_step > user_step or (user_at and indexed_at >= user_at + 1):
        user, progress = {}, ""
        user_step, user_at = indexed_step, indexed_at
        if user_step < 0 or final.get("step_index", -1) <= user_step:
            final = {}
    elif user_at and user_at <= indexed_at < user_at + 1:
        user_at = indexed_at
    elif user_step < 0:
        user_at = indexed_at
    if killed and user_at <= 0:
        user_at = number_or_default(old.get("turn_started_at")) or updated_at
    if user_at <= 0:
        return {}
    previous_step = old.get("turn_input_step")
    new_turn = (
        user_step > previous_step if type(previous_step) is int and user_step >= 0
        else user_at > old_updated
    )
    idle_reason = ""
    failure_model = ""
    if not busy and status == _IDLE and not killed and not canceled and failure and failure["step_index"] > user_step:
        failure_at = _timestamp(failure.get("created_at"))
        if user_at - 1 < failure_at <= updated_at:
            idle_reason = antigravity_limit_reason(failure.get("error"), failure.get("content")) or ""
            failure_model = str(failure.get("model") or "")
    if old and not new_turn and old.get("state") in ("done", "idle"):
        if not (idle_reason and missing_reason):
            return {}
    if old and not new_turn and type(old.get("reply_step_floor")) is int:
        if final.get("step_index", -1) < old["reply_step_floor"]:
            final = {}
    # Require the summary and transcript to agree on the terminal step count before announcing.
    final_at = _timestamp(final.get("created_at"))
    reply = make_reply_preview(final.get("content"))
    if killed:
        state, reason, canceled = "idle", "", True
    elif busy or status == _RUNNING:
        if old and not new_turn:
            return {}
        state, reason = "working", ""
    elif status == _IDLE and count == last_step + 1 and 0 <= user_step <= last_step:
        state, reason = ("done", "NO_TOOL_CALL") if reply and user_at - 1 < final_at <= updated_at else ("idle", "")
    else:
        return {}
    workspace = old.get("workspace") or _workspace(uris)
    interrupted = bool(parent and canceled and state == "idle")
    entry = {
        "updated_at": updated_at, "started_at": old.get("started_at") or user_at,
        "turn_started_at": user_at, "state": state, "unread_done": state == "done",
        "termination_reason": "USER_CANCELED" if interrupted else reason,
        "interrupted": interrupted, "summary_source": source, "workspace": workspace,
        "title": title or old.get("title") or Path(workspace).name, "name": old.get("name", ""),
        "parent_id": parent or old.get("parent_id", ""),
        "prompt": (clean_prompt({"prompt": user.get("content")}) if user.get("source") == "USER_EXPLICIT" else "")
        or (old.get("prompt", "") if not new_turn else ""),
        "model": str(final.get("model") or failure_model or (old.get("model", "") if not new_turn else ""))[:32],
        "start_preview": (old.get("start_preview", "") if not new_turn else "") or progress,
        "reply_preview": reply if state == "done" else "",
    }
    if idle_reason and state == "idle":
        entry["idle_reason"] = idle_reason
        entry["termination_reason"] = "ERROR"
    if user_step >= 0:
        entry.update(turn_input_step=user_step, start_step_floor=user_step + 1)
        if state == "working":
            entry["reply_step_floor"] = user_step + 1
    return entry



def antigravity_quota_pause(root: Path, session_id: str, user_step: int,
                           workspace: str, hook_model: str) -> tuple[Path, str] | None:
    """Verify the latest explicit Gemini turn stopped by quota in the local CLI index."""
    database = root / "conversation_summaries.db"
    if not database.is_file():
        return None
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=.05)) as connection:
        row = connection.execute("""
            SELECT workspace_uris, last_user_input_step_index, last_user_input_time, step_count
            FROM conversation_summaries
            WHERE conversation_id = ? AND status = ? AND not_fully_idle = 0 AND killed = 0
              AND coalesce(parent_conversation_id, '') = ''
              AND coalesce(source, '') IN ('', 'CORTEX_TRAJECTORY_SOURCE_CLI')
              AND coalesce(agent_name, '') = ''
        """, (session_id, _IDLE)).fetchone()
    if not row or not workspace or row[1] not in (-1, user_step):
        return None
    work = Path(workspace)
    if not work.is_absolute() or not work.is_dir():
        return None
    work = work.resolve()
    roots = {comparable_local_path(Path(path).resolve()) for path in _local_workspaces(row[0])}
    if roots != {comparable_local_path(work)}:
        return None
    path = root / "brain" / session_id / ".system_generated" / "logs" / "transcript.jsonl"
    brain = comparable_local_path((root / "brain").resolve())
    if not comparable_local_path(path.resolve()).is_relative_to(brain):
        return None
    before = file_stamp(path)
    user, final, _, last_step, canceled, failure = _latest_turn(path, child=False)
    if before == (0, 0) or before != file_stamp(path):
        return None
    if (not failure or final or canceled or last_step + 1 != row[3]
            or user.get("source") != "USER_EXPLICIT" or user.get("step_index") != user_step
            or failure.get("step_index") != last_step):
        return None
    input_at = _timestamp(user.get("created_at"))
    if not input_at or abs(_timestamp(row[2]) - input_at) >= 1:
        return None
    if antigravity_limit_reason(failure.get("error"), failure.get("content")) != "quota_exhausted":
        return None
    model = failure.get("model") or hook_model
    if not isinstance(model, str) or not re.fullmatch(r"gemini-[a-z0-9][a-z0-9.-]{0,62}", model):
        return None
    return work, model


def discover(
    home: Path, since: float, known: dict[str, dict], *, pending: set[Path] | None = None,
) -> dict[str, dict]:
    """Return recent CLI turns and App children that the hooks may not report."""
    cutoff = datetime.fromtimestamp(int(since), timezone.utc).isoformat(" ")[:19]
    entries = {}
    for source, directory in (("cli", "antigravity-cli"), ("app", "antigravity")):
        root = home / ".gemini" / directory
        database = root / "conversation_summaries.db"
        if not database.is_file():
            continue
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.05)) as conn:
            rows = conn.execute(
                """SELECT conversation_id, title, parent_conversation_id, workspace_uris, status,
                          not_fully_idle, last_modified_time, last_user_input_time, last_user_input_step_index,
                          step_count, killed
                   FROM conversation_summaries
                   WHERE last_modified_time >= ? AND (killed = 0 OR coalesce(parent_conversation_id, '') <> '')
                     AND (? = 'cli' OR (coalesce(parent_conversation_id, '') <> ''
                          AND coalesce(source, '') <> 'CORTEX_TRAJECTORY_SOURCE_CLI'))
                   ORDER BY last_modified_time DESC LIMIT ?""",
                (cutoff, source, _RECENT_LIMIT),
            ).fetchall()
        for row in rows:
            sid = row[0]
            if isinstance(sid, str) and re.fullmatch(r"[\w-]+", sid):
                if entry := _entry(root, row, known.get(sid, {}), since, pending, source=source):
                    if sid not in entries or entry["updated_at"] > entries[sid]["updated_at"]:
                        entries[sid] = entry
    return entries
