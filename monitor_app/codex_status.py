"""Project Codex session records into the monitor's displayed status."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import ntpath
import time
import unicodedata
from typing import Any

from monitor_app.codex_session_store import (
    ATTACHMENT_HEADER, is_background_request,
    prune_codex_sessions, record_model_effort, record_text, record_timestamp,
)
from monitor_app.session_state import SESSION_TTL_SECONDS, WORKING_STALE_SECONDS
from monitor_app.session_tree import SessionCandidate, SessionRow, build_folder_rows, display_name


REASONING_LABELS = {
    "none": "None",
    "minimal": "Minimal",
    "low": "Low",
    "medium": "Medium",
    "high": "High",
    "xhigh": "Extra High",
    "max": "Max",
    "ultra": "Ultra",
}

def new_completion_ids(
    data: dict[str, Any], previous: dict[str, Any], since: float,
) -> tuple[str, ...]:
    """Session IDs of newly observed, unread Codex turn completions."""
    completed = []
    for session_id, entry in data["sessions"].items():
        if entry.get("state") != "done" or not entry.get("unread_done"):
            continue
        updated_at = record_timestamp(entry.get("updated_at"))
        old = previous["sessions"].get(session_id, {})
        if updated_at <= max(since, record_timestamp(old.get("updated_at"))):
            continue
        if entry.get("interrupted") or entry.get("subagent_parent") or is_background_request(entry):
            continue
        if old.get("state") == "done" and entry.get("turn_id") and entry["turn_id"] == old.get("turn_id"):
            continue
        completed.append((updated_at, session_id))
    return tuple(session_id for _, session_id in sorted(completed))


def _model_label(entry: dict[str, Any]) -> str:
    model, effort = record_model_effort(entry)
    return f"{model} · {REASONING_LABELS.get(effort, effort)}" if effort else model


def _approval_title_key(value: object) -> str:
    return unicodedata.normalize("NFC", " ".join(record_text(value).split()))


def _listed_sessions(data: dict, subagents: dict, now: float, pinned: tuple[str, ...] = ()) -> dict:
    sessions = {**data["sessions"], **subagents}
    return {sid: entry for sid, entry in prune_codex_sessions(sessions, now, pinned=pinned).items()
            if not is_background_request(entry)}


def approval_watch_inputs(data: dict, subagents: dict) -> dict[str, tuple]:
    """Identify sidebar changes worth rechecking, independently of row rendering."""
    inputs = {}
    for sid, entry in _listed_sessions(data, subagents, time.time()).items():
        state = entry.get("state")
        if state not in ("working", "waiting"):
            continue
        turn = record_text(entry.get("turn_id"))
        # A repeated request may keep the same tool ID. Older hooks can also omit the turn ID.
        stamp = entry.get("updated_at") if state == "waiting" or not turn else None
        requests = entry.get("pending_requests")
        pending = tuple((record_text(pair[0]), record_text(pair[1])) for pair in requests
                        if isinstance(pair, (list, tuple)) and len(pair) == 2) if isinstance(requests, list) else ()
        inputs[sid] = (state, _approval_title_key(entry.get("name")), turn, stamp, pending,
                       record_text(entry.get("waiting_id")), record_text(entry.get("waiting_tool")))
    return inputs


@dataclass(frozen=True)
class CodexStatus:
    items: tuple[SessionRow, ...] = ()
    unread_done_count: int = 0


def summarize_codex_status(
    data: dict[str, Any], *, now: float | None = None, pinned: tuple[str, ...] = (),
    approval_titles: frozenset[str] = frozenset(),
    subagents: dict[str, dict[str, Any]] | None = None,
    resume_checks: frozenset[tuple[str, str]] = frozenset(),
) -> CodexStatus:
    timestamp = time.time() if now is None else now
    subagents = subagents or {}
    sessions = _listed_sessions(data, subagents, timestamp, pinned)
    subagent_acknowledged_through = record_timestamp(data.get("subagent_acknowledged_through"))
    acknowledged_at = data.get("subagent_acknowledged_at")
    if not isinstance(acknowledged_at, dict):
        acknowledged_at = {}
    approval_keys = {_approval_title_key(title) for title in approval_titles}
    approval_keys.discard("")
    title_counts = Counter(_approval_title_key(entry.get("name")) for entry in sessions.values()
                           if entry.get("state") in ("working", "waiting")) if approval_keys else {}
    candidates = []
    ordered = sorted(sessions.items(), key=lambda item: (record_timestamp(item[1].get("started_at")), item[0]))
    for session_id, entry in ordered:
        cwd = record_text(entry.get("cwd"))
        group = ntpath.normcase(ntpath.normpath(cwd)) if cwd else ""
        folder = (ntpath.basename(ntpath.normpath(cwd)) or cwd) if cwd else ""
        name = record_text(entry.get("name"))
        state = entry.get("state")
        updated_at = record_timestamp(entry.get("updated_at"))
        active = (
            (state in ("working", "waiting") and timestamp - updated_at <= WORKING_STALE_SECONDS)
            or (state == "done" and bool(entry.get("unread_done")))
        )
        if session_id in subagents and state == "done":
            through = max(subagent_acknowledged_through, record_timestamp(acknowledged_at.get(session_id)))
            active = updated_at > through
        approval_key = _approval_title_key(entry.get("name"))
        if state in ("working", "waiting") and approval_key in approval_keys and title_counts.get(approval_key) == 1:
            state = "approval_required"
            active = True
        elif state == "waiting":
            pending = entry.get("pending_requests")
            if not isinstance(pending, list):
                pending = []
            tools = {pair[1] for pair in pending if isinstance(pair, (list, tuple)) and len(pair) == 2
                     and isinstance(pair[1], str)}
            if not tools and entry.get("waiting_tool") == "request_user_input":
                tools.add("request_user_input")
            # Keep automatic permission checks in the working state until the user is needed.
            if "request_user_input" not in tools:
                state = "working"
        active = active and timestamp - updated_at <= SESSION_TTL_SECONDS
        prompt = record_text(entry.get("prompt"))
        if prompt == ATTACHMENT_HEADER[:30] + "…":
            prompt = ""  # Older entries may contain only the truncated attachment heading.
        title = display_name(name) if name and name != folder else prompt or "Codex"
        model = _model_label(entry)
        if entry.get("thread_source") == "claude-pm":
            model = f"claude-pm · {model}" if model else "claude-pm"
        parent = record_text(entry.get("subagent_parent"))
        idle_reason = record_text(entry.get("idle_reason")) if state == "idle" and timestamp - updated_at <= SESSION_TTL_SECONDS else ""
        if idle_reason == "quota_exhausted" and (session_id, record_text(entry.get("turn_id"))) in resume_checks:
            idle_reason = "resume_check"
        interrupted = bool(parent and (entry.get("interrupted") or idle_reason) and state == "idle")
        row = SessionRow(
            state=state if active else "idle", title=title, prompt=prompt,
            model=model, updated_at=updated_at,
            reply_preview=record_text(entry.get("reply_preview")),
            start_preview=record_text(entry.get("start_preview")),
            started_at=record_timestamp(entry.get("started_at")), session_id=session_id,
            interrupted=interrupted,
            idle_reason=idle_reason,
        )
        candidates.append(SessionCandidate(
            group, folder, row, active or bool(idle_reason), parent,
            visible_with_parent=interrupted, completed=state == "done",
        ))

    return CodexStatus(
        tuple(build_folder_rows(candidates, pinned, now=timestamp)),
        sum(item.row.state == "done" and not item.terminal_subagent_expired(timestamp) for item in candidates),
    )
