"""Record Codex hook events in the monitor's session store."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

from monitor_app.cli_discovery import PROBE_ENV
from monitor_app.codex_session_store import (
    codex_prompt_preview, prune_codex_sessions, retain_codex_session, record_text, record_timestamp, codex_status_path, read_codex_data,
)
from monitor_app.monitor_preferences import load_preferences
from monitor_app.session_reply import make_reply_preview
from monitor_app.status_store import save_status_data, status_file_lock


HOOK_EVENTS = {
    "SessionStart", "UserPromptSubmit", "PermissionRequest", "PreToolUse", "PostToolUse",
    "Stop", "Interrupt", "SessionEnd",
}


def _matching_request(pending: list, tool_use_id: str, tool: str) -> int | None:
    # Prefer exact IDs even when an older anonymous request has the same tool name.
    if tool_use_id:
        for i, (request_id, _) in enumerate(pending):
            if request_id == tool_use_id:
                return i
    for i, (request_id, request_tool) in enumerate(pending):
        if request_id and tool_use_id:
            continue
        if request_tool == tool or (len(pending) == 1 and not (request_tool and tool)):
            return i
    return None


def _cli_effort() -> str:
    if os.name != "nt":
        return ""
    try:
        from monitor_app.codex_exec_metadata import exec_effort
        return exec_effort()
    except (OSError, AttributeError, ValueError):
        return ""


def _record_source(entry: dict, payload: dict, session_id: str) -> None:
    source = record_text(payload.get("thread_source"))
    if source:
        entry["thread_source"] = source
        return
    if "thread_source" in entry or not entry.get("transcript"):
        return
    try:
        with Path(entry["transcript"]).open("rb") as transcript:
            header = json.loads(transcript.readline(512 * 1024))
    except (OSError, ValueError):
        return
    meta = header.get("payload") if isinstance(header, dict) and header.get("type") == "session_meta" else None
    if isinstance(meta, dict) and meta.get("id") == session_id:
        entry["thread_source"] = record_text(meta.get("thread_source"))


def record_hook_event(
    payload: dict, *, path: Path | None = None, now: float | None = None,
) -> None:
    event = record_text(payload.get("hook_event_name"))
    session_id = record_text(payload.get("session_id"))
    if os.environ.get(PROBE_ENV) or event not in HOOK_EVENTS or not session_id or payload.get("agent_id"):
        return

    if event == "PreToolUse" and payload.get("tool_name") != "request_user_input":
        return

    timestamp = time.time() if now is None else now
    target = path or codex_status_path()
    if event == "PostToolUse":
        # Atomic snapshots allow an unchanged heartbeat to return without taking the write lock.
        snapshot = read_codex_data(target, attempts=8)["sessions"].get(session_id)
        if (isinstance(snapshot, dict) and snapshot.get("state") == "working"
                and timestamp - record_timestamp(snapshot.get("updated_at")) < 30):
            return
    reply_preview = make_reply_preview(payload.get("last_assistant_message")) if event == "Stop" else ""
    hook_failure = None
    if event == "Stop" and (transcript := record_text(payload.get("transcript_path"))):
        from monitor_app.codex_session_recovery import latest_codex_failure

        hook_failure = latest_codex_failure(transcript, record_text(payload.get("turn_id")))
    with status_file_lock(target):
        data = read_codex_data(target, attempts=8)
        sessions = data["sessions"]
        previous = sessions.get(session_id, {})
        pinned = load_preferences(target.with_name("settings.json")).gpt_pinned_sessions
        if session_id not in pinned and not retain_codex_session(previous, timestamp):
            previous = {}
        state = previous.get("state", "idle")
        turn_id = record_text(payload.get("turn_id"))
        tool = record_text(payload.get("tool_name"))
        tool_use_id = record_text(payload.get("tool_use_id"))
        previous_turn = record_text(previous.get("turn_id"))

        if (event not in ("SessionStart", "UserPromptSubmit")
                and turn_id and previous_turn and turn_id != previous_turn):
            # A missed UserPromptSubmit can leave the prior turn cached. The
            # transcript lets a terminal hook distinguish this from a late hook.
            if event not in ("Stop", "Interrupt"):
                return
            from monitor_app.codex_session_recovery import latest_turn_event

            latest = latest_turn_event(record_text(payload.get("transcript_path")) or record_text(previous.get("transcript")))
            if not latest or latest[0] != turn_id or latest[2] < record_timestamp(previous.get("updated_at")):
                return
        pending = []
        if state == "waiting":
            pending = previous.get("pending_requests")
            if not isinstance(pending, list) or not pending:
                pending = [[record_text(previous.get("waiting_id")), record_text(previous.get("waiting_tool"))]]
        if event == "SessionStart":
            if previous:
                return  # Opening or compacting the thread does not change its last activity.
        elif event == "UserPromptSubmit":
            if turn_id and turn_id == previous_turn and (
                state in ("waiting", "done") or previous.get("interrupted") or previous.get("turn_failed")
            ):
                return  # The transcript or a later hook has already advanced this turn.
            state = "working"
        elif event in ("PermissionRequest", "PreToolUse"):
            if turn_id and turn_id == previous_turn and (
                state == "done" or previous.get("interrupted") or previous.get("turn_failed")
            ):
                return
            if not tool_use_id or not any(item[0] == tool_use_id for item in pending):
                pending.append([tool_use_id, tool])
            state = "waiting"
        elif event == "PostToolUse":
            if state == "waiting":
                index = _matching_request(pending, tool_use_id, tool)
                if index is None:
                    return
                pending.pop(index)
            elif state != "working" or timestamp - record_timestamp(previous.get("updated_at")) < 30:
                return
            state = "waiting" if pending else "working"
        elif event == "Stop":
            if previous.get("turn_failed") and (not turn_id or turn_id == previous_turn):
                return
            if previous.get("interrupted") and (not turn_id or turn_id == previous_turn):
                return
            if hook_failure is None and turn_id and turn_id == previous_turn and state == "done":
                # Transcript recovery can record completion before the hook arrives.
                # Enrich that same turn without restoring an acknowledged completion.
                if payload.get("stop_hook_active") is True or (reply_preview and not previous.get("reply_preview")):
                    if reply_preview:
                        previous["reply_preview"] = reply_preview
                    else:
                        previous.pop("reply_preview", None)
                    sessions[session_id] = previous
                    save_status_data(data, target)
                return
            state = "idle" if hook_failure is not None else "done"
        elif event in ("Interrupt", "SessionEnd"):
            if state not in ("working", "waiting"):
                return  # Keep an unread completion and preserve parents when Codex unloads a thread.
            state = "idle"

        entry = dict(previous)
        entry.update(
            state=state,
            updated_at=timestamp,
            started_at=previous.get("started_at", timestamp),
            cwd=record_text(previous.get("cwd")) or record_text(payload.get("cwd")),
            model=record_text(payload.get("model")) or record_text(previous.get("model")),
            transcript=record_text(payload.get("transcript_path")) or record_text(previous.get("transcript")),
            turn_id=turn_id if event == "UserPromptSubmit" else turn_id or previous_turn,
            unread_done=state == "done",
            interrupted=event == "Interrupt",
            pending_requests=pending if state == "waiting" else [],
        )
        if (turn_id and turn_id != previous_turn) or (event == "UserPromptSubmit" and not turn_id):
            entry.pop("start_preview", None)
        entry.pop("waiting_id", None)
        entry.pop("waiting_tool", None)
        if event in ("UserPromptSubmit", "Stop", "Interrupt", "SessionEnd"):
            entry.pop("idle_reason", None)
            entry.pop("turn_failed", None)
        if hook_failure is not None:
            entry["turn_failed"] = True
            if hook_failure:
                entry["idle_reason"] = hook_failure
        if event == "Stop" and state == "done" and reply_preview and (turn_id or not previous_turn):
            entry["reply_preview"] = reply_preview
        elif event == "Stop" or state != "done":
            entry.pop("reply_preview", None)
        if event == "UserPromptSubmit":
            entry.pop("transcript_recovered", None)
            entry["prompt"] = codex_prompt_preview(payload)
            _record_source(entry, payload, session_id)
            cli_effort = _cli_effort() if entry.get("thread_source") in (None, "claude-pm") else ""
            if cli_effort:
                # The cached thread metadata can still refer to the previous turn.
                entry.pop("reasoning_effort", None)
                entry.pop("reasoning_effort_model", None)
            entry["exec_reasoning_effort"] = cli_effort
            entry["exec_reasoning_effort_model"] = entry["model"] if cli_effort else ""
        sessions[session_id] = entry
        data["sessions"] = prune_codex_sessions(sessions, timestamp, pinned=pinned)
        if state == "done":
            data["last_completed_at"] = timestamp
        save_status_data(data, target)


def main(argv: list[str] | None = None) -> int:
    if (sys.argv[1:] if argv is None else argv) != ["hook"] or os.environ.get(PROBE_ENV):
        return 0
    try:
        payload = json.load(sys.stdin.buffer)
        if isinstance(payload, dict):
            record_hook_event(payload)
    except (AttributeError, OSError, ValueError):
        # Hooks are observers. A transient error must not interrupt or add text to a turn.
        return 0
    return 0
