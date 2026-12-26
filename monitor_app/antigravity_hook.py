"""Track Antigravity session state for the monitor.

Reads hook payloads from stdin (`PreInvocation`, `Stop`, etc.) and updates
`data/antigravity-status.json` for the overlay UI.
Standard library only.
"""
from __future__ import annotations

from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

from monitor_app.antigravity_reply import read_final_reply, read_latest_error_step, read_start_progress
from monitor_app.app_storage import data_directory
from monitor_app.monitor_preferences import load_preferences
from monitor_app.session_state import (
    SESSION_TTL_SECONDS, WORKING_STALE_SECONDS, acknowledge_completion, number_or_default, prune_sessions_by_age,
)
from monitor_app.provider_limits import antigravity_limit_reason
from monitor_app.session_tree import SessionCandidate, SessionRow, build_folder_rows, display_name
from monitor_app.status_store import load_status_strict, save_status_data as save_session_data, status_file_lock

WORKING_EVENTS = frozenset({"SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "PostInvocation"})
DONE_EVENTS = frozenset({"Stop"})
FINAL_REPLY_REASONS = frozenset({"NO_TOOL_CALL", "MODEL_STOP"})
WAITING_TOOLS = frozenset({"ask_question", "request_user_input"})
PROGRESS_EVENTS = frozenset({"PreInvocation", "PreToolUse", "PostToolUse", "PostInvocation"})
PROGRESS_FIELDS = ("start_step_floor", "turn_input_step", "start_preview")


@dataclass(frozen=True)
class AntigravityStatus:
    working_count: int = 0
    waiting_count: int = 0
    unread_done_count: int = 0
    latest_title: str = ""
    last_completed_at: float = 0.0
    latest_error: bool = False
    latest_detail: str = ""
    items: tuple[SessionRow, ...] = ()


def antigravity_status_path() -> Path:
    """Return the local status JSON path shared between hooks and the overlay."""
    return data_directory() / "antigravity-status.json"


def antigravity_summaries_db_path(source: str = "app") -> Path:
    """Return the conversation summaries DB for the App or CLI installation."""
    directory = "antigravity-cli" if source == "cli" else "antigravity"
    return Path.home() / ".gemini" / directory / "conversation_summaries.db"


def _transcript_summary_source(payload: dict[str, Any], session_id: str) -> str:
    raw_path = payload.get("transcriptPath")
    if not isinstance(raw_path, str):
        return ""
    parts = tuple(part.casefold() for part in Path(raw_path).parts[-7:])
    if len(parts) != 7 or parts[0] != ".gemini" or parts[2:] != (
        "brain", session_id.casefold(), ".system_generated", "logs", "transcript.jsonl",
    ):
        return ""
    return {"antigravity": "app", "antigravity-cli": "cli"}.get(parts[1], "")


def lookup_session_info(conversation_id: str, *, db_path: Path | None = None) -> tuple[str, str]:
    """Read session title and parent_conversation_id from Antigravity's local DB (read-only)."""
    target = db_path or antigravity_summaries_db_path()
    if not conversation_id or not target.is_file():
        return "", ""
    uri = f"{target.resolve().as_uri()}?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as conn:
            row = conn.execute(
                "SELECT title, parent_conversation_id FROM conversation_summaries WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
    except sqlite3.Error:
        return "", ""
    if not row:
        return "", ""
    title = str(row[0] or "").strip()
    parent_id = str(row[1] or "").strip()
    return title, parent_id


def _summary_timestamp(value: str) -> float:
    # Antigravity writes up to nanoseconds, while Python 3.10 expects milliseconds or microseconds.
    value = re.sub(r"(\.\d{6})\d+(?=[+-])", r"\1", value.replace("Z", "+00:00"))
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return 0.0
    return parsed.timestamp() if parsed.tzinfo is not None else 0.0


def lookup_session_states(
    session_ids: list[str], *, db_path: Path | None = None,
) -> tuple[set[str], dict[str, float]]:
    """Read removed IDs and latest fully idle times in the existing indexed DB lookup."""
    ids = [sid for sid in session_ids if sid]
    target = db_path or antigravity_summaries_db_path()
    if not ids or not target.is_file():
        return set(), {}
    uri = f"{target.resolve().as_uri()}?mode=ro"
    placeholders = ",".join("?" for _ in ids)
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as conn:
            try:
                rows = conn.execute(
                    f"""SELECT conversation_id, killed,
                               CASE WHEN killed != 0 OR (status = 'CASCADE_RUN_STATUS_IDLE' AND not_fully_idle = 0)
                                    THEN last_modified_time END
                        FROM conversation_summaries WHERE conversation_id IN ({placeholders})""",
                    ids,
                ).fetchall()
            except sqlite3.OperationalError as exc:
                if "no such column" not in str(exc):
                    raise
                rows = conn.execute(
                    f"""SELECT conversation_id, killed, NULL FROM conversation_summaries
                        WHERE killed != 0 AND conversation_id IN ({placeholders})""",
                    ids,
                ).fetchall()
    except sqlite3.Error:
        return set(), {}
    killed = {sid for sid, removed, _ in rows if removed}
    idle_times = {sid: _summary_timestamp(value) for sid, _, value in rows if isinstance(value, str)}
    return killed, idle_times


def _clean_title(payload: dict[str, Any]) -> str:
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list):
        for item in workspaces:
            if isinstance(item, str) and item.strip():
                return Path(item).name or item
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return Path(cwd).name or cwd
    return ""


def _workspace_path(payload: dict[str, Any]) -> str:
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list):
        for item in workspaces:
            if isinstance(item, str) and item.strip():
                return item
    cwd = payload.get("cwd")
    return cwd if isinstance(cwd, str) else ""


def _clean_prompt(payload: dict[str, Any]) -> str:
    raw = payload.get("lastUserInput")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = " ".join(raw.split())
    return text[:30] + "…" if len(text) > 30 else text


def _clean_model(payload: dict[str, Any]) -> str:
    raw = payload.get("modelName")
    if not isinstance(raw, str) or not raw.strip():
        return ""
    return " ".join(raw.split())[:32]


def load_status_data(path: Path | None = None) -> dict[str, Any]:
    """Load raw status dictionary from disk, returning empty state on error."""
    target = path or antigravity_status_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"sessions": {}, "last_completed_at": 0.0}
    if not isinstance(data, dict):
        return {"sessions": {}, "last_completed_at": 0.0}
    sessions = data.get("sessions")
    if not isinstance(sessions, dict):
        sessions = {}
    last_completed = data.get("last_completed_at", 0.0)
    try:
        last_completed_at = float(last_completed)
    except (TypeError, ValueError):
        last_completed_at = 0.0
    return {"sessions": sessions, "last_completed_at": last_completed_at}


def save_status_data(data: dict[str, Any], path: Path | None = None) -> None:
    save_session_data(data, path or antigravity_status_path())


def record_hook_event(
    payload: dict[str, Any],
    *,
    path: Path | None = None,
    now: float | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Update the shared status file from a single Antigravity hook payload."""
    event_name = str(payload.get("hookEventName") or "").strip()
    if not event_name:
        return load_status_data(path)

    timestamp = time.time() if now is None else now
    session_id = str(payload.get("conversationId") or "default").strip() or "default"
    target = path or antigravity_status_path()
    reason = str(payload.get("terminationReason") or "")
    reply_preview = ""
    reply_step_floor = None
    input_step = None
    progress = ""
    invocation_floor = payload.get("initialNumSteps") if event_name == "PreInvocation" else None
    transcript_path = payload.get("transcriptPath")
    normal_stop = event_name in DONE_EVENTS and reason.upper() in FINAL_REPLY_REASONS and not payload.get("error")
    limit = antigravity_limit_reason(payload.get("error")) if event_name in DONE_EVENTS and reason == "ERROR" else None
    snapshot = {}
    if (normal_stop and payload.get("fullyIdle") is not False) or limit is not None or (
        event_name in PROGRESS_EVENTS and transcript_path
    ):
        previous = load_status_data(target)["sessions"].get(session_id, {})
        snapshot = previous if isinstance(previous, dict) else {}
    error_step = None
    if limit is not None:
        reply_step_floor = snapshot.get("reply_step_floor")
        if type(reply_step_floor) is int:
            error_step = read_latest_error_step(transcript_path)
            if limit == "quota_exhausted" and error_step is not None and error_step >= reply_step_floor:
                input_step, _ = read_start_progress(transcript_path, reply_step_floor, before_step=error_step)
    elif normal_stop and payload.get("fullyIdle") is not False:
        reply_step_floor = snapshot.get("reply_step_floor")
        if type(reply_step_floor) is int:
            reply_preview = read_final_reply(transcript_path, reply_step_floor)
    elif event_name in PROGRESS_EVENTS and transcript_path:
        first_step = snapshot.get("start_step_floor", invocation_floor)
        if type(first_step) is int:
            input_step, progress = read_start_progress(
                transcript_path, first_step, before_step=invocation_floor if type(invocation_floor) is int else None,
            )
    pinned = load_preferences(target.with_name("settings.json")).ag_pinned_sessions
    with status_file_lock(target, timeout=2.0):
        data = load_status_strict(target)  # 읽기 실패 시 덮어쓰지 않음
        sessions = data["sessions"]
        existing = sessions.get(session_id)
        if not isinstance(existing, dict):
            existing = {}
        folder_name = _clean_title(payload)
        previous_source = existing.get("summary_source", "app")
        source = _transcript_summary_source(payload, session_id) or previous_source
        session_title, parent_id = lookup_session_info(
            session_id, db_path=db_path or antigravity_summaries_db_path(source),
        )
        if source == previous_source:
            parent_id = parent_id or str(existing.get("parent_id") or "")
        if parent_id:
            title = folder_name or str(existing.get("title") or "") or session_title
        else:
            title = session_title or folder_name or str(existing.get("title") or "")
        hook_prompt = _clean_prompt(payload)
        previous_prompt = str(existing.get("prompt") or "")
        prompt = hook_prompt or previous_prompt
        hook_model = _clean_model(payload)
        model = hook_model or str(existing.get("model") or "")
        extra = {
            "workspace": str(existing.get("workspace") or "") or _workspace_path(payload),  # 묶음 기준(처음 값 유지)
            "started_at": existing.get("started_at") or timestamp,  # 목록 순서 고정용
            "name": str(existing.get("name") or ""),
            "parent_id": parent_id,  # Antigravity DB의 실제 부모 conversation_id
        }
        if source == "cli":
            extra["summary_source"] = source

        progress_fields = {key: existing[key] for key in PROGRESS_FIELDS if key in existing}
        if event_name in DONE_EVENTS:
            current_floor = existing.get("reply_step_floor")
            if hook_prompt and previous_prompt and hook_prompt != previous_prompt and type(current_floor) is int:
                return data
            # A repeated final Stop cannot replace or reopen a completion already recorded.
            if normal_stop and current_floor is None and existing.get("state") == "done":
                if str(existing.get("termination_reason") or "").upper() in FINAL_REPLY_REASONS:
                    return data
            if normal_stop and existing.get("state") == "idle" and existing.get("termination_reason") == "ERROR":
                return data
            if limit is not None:
                if type(current_floor) is int and error_step is not None and error_step < current_floor:
                    return data
                if current_floor is None and existing.get("state") == "done" and (
                    str(existing.get("termination_reason") or "").upper() in FINAL_REPLY_REASONS
                ):
                    return data
            # A newer invocation may have started while the transcript flushed.
            if (type(reply_step_floor) is int and reply_step_floor != current_floor
                    and existing.get("state") in ("working", "waiting")):
                return data
            canceled = reason == "USER_CANCELED"
            still_working = limit is not None and payload.get("fullyIdle") is False
            stopped = canceled or limit is not None
            reply_fields: dict[str, Any] = {}
            if limit and not still_working:
                reply_fields["idle_reason"] = limit
                if limit == "quota_exhausted":
                    if hook_model:
                        reply_fields["quota_failure_model"] = hook_model
                    if type(input_step) is int and "turn_input_step" not in progress_fields:
                        progress_fields["turn_input_step"] = input_step
            if still_working and type(current_floor) is int:
                reply_fields["reply_step_floor"] = current_floor
            if reply_preview and reply_step_floor == current_floor:
                reply_fields["reply_preview"] = reply_preview
            if normal_stop and payload.get("fullyIdle") is False and type(current_floor) is int:
                reply_fields["reply_step_floor"] = current_floor
            sessions[session_id] = {
                "state": "working" if still_working else "idle" if stopped else "done",
                "updated_at": timestamp,
                "unread_done": not stopped,
                "title": title,
                "prompt": prompt,
                "model": model,
                "termination_reason": reason,
                **reply_fields,
                **progress_fields,
                **extra,
            }
            if not stopped:
                data["last_completed_at"] = timestamp
        elif event_name in WORKING_EVENTS:
            step_floor = existing.get("reply_step_floor")
            if event_name == "PreInvocation":
                if type(invocation_floor) is int and type(step_floor) is int and invocation_floor < step_floor:
                    return data
                step_floor = invocation_floor
                if "start_step_floor" not in progress_fields and type(invocation_floor) is int and invocation_floor >= 0:
                    progress_fields["start_step_floor"] = invocation_floor

            # Antigravity can open another invocation for system events. Only a newer
            # explicit user input in the transcript starts a new preview.
            if existing.get("start_step_floor") == snapshot.get("start_step_floor"):
                first_step = progress_fields.get("start_step_floor")
                if input_step is not None and type(first_step) is int:
                    if input_step >= first_step:
                        first_step = input_step + 1
                        progress_fields = {"start_step_floor": first_step}
                        if type(step_floor) is not int or step_floor < first_step:
                            step_floor = first_step
                    progress_fields["turn_input_step"] = input_step
                if progress and not progress_fields.get("start_preview"):
                    progress_fields["start_preview"] = progress
            next_state = "working"
            if event_name == "PreToolUse":
                tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
                tool_name = str(tool_call.get("name") or "")
                tool_args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
                if tool_name in WAITING_TOOLS or (tool_name == "run_command" and bool(tool_args.get("BypassSandbox"))):
                    next_state = "waiting"
            sessions[session_id] = {
                "state": next_state,
                "updated_at": timestamp,
                "unread_done": False,
                "title": title,
                "prompt": prompt,
                "model": model,
                "termination_reason": "",
                **({"reply_step_floor": step_floor} if type(step_floor) is int and step_floor >= 0 else {}),
                **progress_fields,
                **extra,
            }
        else:
            return data

        data["sessions"] = prune_sessions_by_age(sessions, timestamp, pinned=pinned, parent_key="parent_id")
        save_status_data(data, target)
        return data


def acknowledge_antigravity_status(
    path: Path | None = None, *, session_id: str | None, through: float, now: float | None = None,
    pinned: tuple[str, ...] = (), resume_checks: frozenset[tuple[str, str]] = frozenset(),
) -> AntigravityStatus:
    """Acknowledge completions through the cutoff and return the updated status."""
    timestamp = time.time() if now is None else now
    target = path or antigravity_status_path()
    with status_file_lock(target, timeout=0.04):
        data = load_status_strict(target)
        sessions = prune_sessions_by_age(data["sessions"], timestamp, pinned=pinned, parent_key="parent_id")
        if acknowledge_completion(sessions, session_id, through):
            data["sessions"] = sessions
            save_status_data(data, target)
    return summarize_antigravity_status(data, now=timestamp, pinned=pinned, resume_checks=resume_checks)


def summarize_antigravity_status(
    data: dict[str, Any],
    *,
    now: float | None = None,
    pinned: tuple[str, ...] = (),
    db_path: Path | None = None,
    resume_checks: frozenset[tuple[str, str]] = frozenset(),
) -> AntigravityStatus:
    """Compute active working/unread-done counts from status data."""
    timestamp = time.time() if now is None else now
    sessions = data.get("sessions")
    if not isinstance(sessions, dict):
        return AntigravityStatus()
    sessions = prune_sessions_by_age(sessions, timestamp, pinned=pinned, parent_key="parent_id")

    working_count = 0
    waiting_count = 0
    unread_done_count = 0
    latest_title = ""
    latest_detail = ""
    latest_updated = -1.0
    latest_error = False
    candidates: list[SessionCandidate] = []

    def format_detail(entry: dict[str, Any]) -> str:
        detail = str(entry.get("reply_preview") or entry.get("start_preview") or entry.get("prompt") or "").strip()
        model = str(entry.get("model") or "").strip()
        lines = [line for line in (detail, f"({model})" if model else "") if line]
        return "\n".join(lines)

    if db_path is not None:
        killed_ids, idle_times = lookup_session_states([str(sid) for sid in sessions], db_path=db_path)
    else:
        ids_by_source: dict[str, list[str]] = {"app": [], "cli": []}
        for sid, entry in sessions.items():
            source = "cli" if isinstance(entry, dict) and entry.get("summary_source") == "cli" else "app"
            ids_by_source[source].append(str(sid))
        killed_ids, idle_times = set(), {}
        for source, ids in ids_by_source.items():
            if ids:
                killed, idle = lookup_session_states(ids, db_path=antigravity_summaries_db_path(source))
                killed_ids.update(killed)
                idle_times.update(idle)

    for session_id, entry in sessions.items():
        if not isinstance(entry, dict):
            continue
        try:
            updated_at = float(entry.get("updated_at", 0.0))
        except (TypeError, ValueError):
            continue
        state = entry.get("state")
        if timestamp - updated_at > SESSION_TTL_SECONDS and not entry.get("parent_id"):
            state = "idle"
        parent_id = str(entry.get("parent_id") or "").strip()
        killed = str(session_id) in killed_ids
        idle_at = idle_times.get(str(session_id), 0.0)
        if killed:
            if not parent_id or state == "done":
                continue
            if entry.get("termination_reason") != "USER_CANCELED" and updated_at < idle_at <= timestamp:
                updated_at = idle_at
            state = "idle"
        if state in ("working", "waiting") and updated_at < idle_at <= timestamp:
            state, updated_at = "idle", idle_at
        workspace = str(entry.get("workspace") or "")
        folder = (Path(workspace).name or workspace) if workspace else ""
        label = str(entry.get("name") or "") or str(entry.get("title") or "") or folder

        idle_reason = str(entry.get("idle_reason") or "") if state == "idle" and timestamp - updated_at <= SESSION_TTL_SECONDS else ""
        if idle_reason == "quota_exhausted" and (session_id, str(entry.get("turn_input_step"))) in resume_checks:
            idle_reason = "resume_check"
        interrupted = bool(parent_id and state == "idle" and (
            killed or idle_reason or entry.get("termination_reason") == "USER_CANCELED"
        ))

        def add(row_state: str, active: bool) -> SessionCandidate:
            candidate = SessionCandidate(
                os.path.normcase(os.path.normpath(workspace)) if workspace else "",
                folder, SessionRow(
                    state=row_state,
                    title=display_name(label),
                    prompt=str(entry.get("prompt") or ""),
                    reply_preview=str(entry.get("reply_preview") or ""),
                    start_preview=str(entry.get("start_preview") or ""),
                    model=str(entry.get("model") or ""),
                    updated_at=updated_at,
                    started_at=number_or_default(entry.get("started_at"), updated_at),
                    session_id=str(session_id),
                    interrupted=interrupted,
                    idle_reason=idle_reason,
                ), active, parent_id=parent_id,
                visible_with_parent=interrupted, completed=state == "done",
            )
            candidates.append(candidate)
            return candidate

        if state in ("working", "waiting") and timestamp - updated_at <= WORKING_STALE_SECONDS:
            if state == "waiting":
                waiting_count += 1
            else:
                working_count += 1
            add(state, True)
            if updated_at > latest_updated:
                latest_updated = updated_at
                latest_title = str(entry.get("title") or "")
                latest_detail = format_detail(entry)
        elif state == "done" and entry.get("unread_done"):
            is_error = entry.get("termination_reason") == "ERROR"
            if add("error" if is_error else "done", True).terminal_subagent_expired(timestamp):
                continue
            unread_done_count += 1
            if is_error:
                latest_error = True
            if working_count == 0 and waiting_count == 0 and updated_at > latest_updated:
                latest_updated = updated_at
                latest_title = str(entry.get("title") or "")
                latest_detail = format_detail(entry)
        else:
            add("idle", bool(idle_reason))

    try:
        last_completed_at = float(data.get("last_completed_at", 0.0))
    except (TypeError, ValueError):
        last_completed_at = 0.0

    return AntigravityStatus(
        working_count=working_count,
        waiting_count=waiting_count,
        unread_done_count=unread_done_count,
        latest_title=latest_title,
        last_completed_at=last_completed_at,
        latest_error=latest_error,
        latest_detail=latest_detail,
        items=tuple(build_folder_rows(candidates, pinned, now=timestamp)),
    )


def read_antigravity_status(
    path: Path | None = None,
    *,
    now: float | None = None,
    pinned: tuple[str, ...] = (),
    db_path: Path | None = None,
    resume_checks: frozenset[tuple[str, str]] = frozenset(),
) -> AntigravityStatus:
    """Read and summarize the current Antigravity status from disk."""
    return summarize_antigravity_status(
        load_status_strict(path or antigravity_status_path()), now=now, pinned=pinned,
        db_path=db_path, resume_checks=resume_checks,
    )


def main() -> int:
    output: dict[str, Any] = {}
    raw = ""
    try:
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8", errors="replace")
        raw = sys.stdin.read().lstrip("\ufeff")
        payload = json.loads(raw) if raw.strip() else {}
        if isinstance(payload, dict):
            if payload.get("hookEventName") == "PreToolUse":
                output = {"decision": "allow"}
            record_hook_event(payload)
    except Exception as exc:
        try:
            err_path = antigravity_status_path().with_name("hook-error.log")
            err_path.parent.mkdir(parents=True, exist_ok=True)
            with err_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}\n")
        except Exception as log_error:
            if sys.stderr is not None:
                with suppress(OSError, ValueError):
                    print(f"ANTIGRAVITY_HOOK_LOG_WRITE_FAILED {type(log_error).__name__} "
                          f"hook_error={type(exc).__name__}", file=sys.stderr, flush=True)
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
