"""Track Claude Code session state for the monitor.

Two entry points, both fed JSON on stdin by Claude Code:

- ``python claude_status.py statusline``: status line command. Saves
  ``rate_limits.five_hour`` / ``rate_limits.seven_day`` to
  ``data/claude-usage.json`` and prints a short line.
- ``python claude_status.py hook``: hook command (UserPromptSubmit, PreToolUse,
  PostToolUse, PostToolUseFailure, Notification, Stop, StopFailure, SessionEnd). Updates
  ``data/claude-status.json``. Prints nothing, because
  UserPromptSubmit stdout would be added to Claude's context.

Standard library only.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import os
from pathlib import Path
import sys
import time
from typing import Any

from monitor_app.app_storage import data_directory
from monitor_app.claude_limit import claude_limit_reason
from monitor_app.claude_internal_agents import INTERNAL_AGENT_PARENT_LIMIT, read_internal_subagents
from monitor_app.claude_session_metadata import claude_idle_at, read_claude_session_metadata
from monitor_app.claude_transcript import (
    EMPTY_TRANSCRIPT, TranscriptState, TranscriptTurn, read_transcript_parent, read_transcript_state,
    transcript_interruption_at,
)
from monitor_app.cli_discovery import PROBE_ENV
from monitor_app.monitor_preferences import load_preferences
from monitor_app.session_reply import make_reply_preview
from monitor_app.session_state import SESSION_TTL_SECONDS, WORKING_STALE_SECONDS, acknowledge_completion, number_or_default, prune_sessions_by_age
from monitor_app.session_state import clean_prompt as _clean_prompt
from monitor_app.session_tree import SessionCandidate, SessionRow, build_folder_rows, display_name
from monitor_app.status_store import load_status_strict, save_status_data, status_file_lock
TRANSCRIPT_CREATION_GRACE_SECONDS = 30
TOOL_COMPLETION_EVENTS = frozenset({"PostToolUse", "PostToolUseFailure"})
TOOL_EVENTS = TOOL_COMPLETION_EVENTS | {"PreToolUse"}
WAITING_NOTIFICATIONS = frozenset({"permission_prompt", "elicitation_dialog", "elicitation_url_dialog", "agent_needs_input"})


def _data_dir() -> Path:
    return data_directory()


def _transcript_deleted(entry: dict[str, Any], now: float) -> bool:
    """Hide removed transcripts while allowing new Claude sessions to create theirs."""
    transcript = entry.get("transcript")
    if not isinstance(transcript, str) or not transcript or os.path.exists(transcript):
        return False
    return not (entry.get("awaiting_transcript") is True
                and entry.get("state") in ("working", "waiting")
                and now - number_or_default(entry.get("updated_at")) <= TRANSCRIPT_CREATION_GRACE_SECONDS)


def prune_claude_sessions(sessions: dict[str, Any], now: float, *, pinned: tuple[str, ...] = (),
                          resolve_transcripts: bool = False) -> dict[str, dict[str, Any]]:
    """Retain recent or pinned records and their recorded ancestors while transcripts exist."""
    if resolve_transcripts:
        sessions = dict(sessions)
        for key, entry in prune_sessions_by_age(sessions, now, pinned=pinned).items():
            if "subagent_parent" not in entry:
                transcript = str(entry.get("transcript") or "")
                if parent := read_transcript_parent(entry, key, transcript, resolve=True):
                    sessions[key] = dict(entry, subagent_parent=parent)
    kept = prune_sessions_by_age(sessions, now, pinned=pinned, parent_key="subagent_parent")
    return {key: value for key, value in kept.items() if not _transcript_deleted(value, now)}


def claude_status_path() -> Path:
    return _data_dir() / "claude-status.json"


def claude_sessions_path() -> Path:
    """Per-session model / context / name, written only by the statusline (no race with hooks)."""
    return _data_dir() / "claude-sessions.json"


def _clean_text(raw: Any, limit: int) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = " ".join(raw.split())
    return text[:limit - 1] + "…" if len(text) > limit else text


def record_session_meta(payload: dict[str, Any], *, path: Path | None = None, now: float | None = None) -> bool:
    """Save model name, context usage and session name for one session from a statusline payload."""
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        return False
    timestamp = time.time() if now is None else now
    model = payload.get("model") if isinstance(payload.get("model"), dict) else {}
    context = payload.get("context_window") if isinstance(payload.get("context_window"), dict) else {}
    try:
        context_used = round(float(context.get("used_percentage")))
    except (TypeError, ValueError):
        context_used = None
    entry = {
        "updated_at": timestamp,
        "model": _clean_text(model.get("display_name"), 24),
        "context": context_used,
        "name": _clean_text(payload.get("session_name"), 24),
    }
    target = path or claude_sessions_path()
    with status_file_lock(target, timeout=2.0):
        data = load_status_strict(target)
        pinned = load_preferences(target.with_name("settings.json")).pinned_sessions
        sessions = prune_claude_sessions(data["sessions"], timestamp, pinned=pinned)
        previous = sessions.get(session_id, {})
        elapsed = timestamp - float(previous.get("updated_at", 0))
        if elapsed < 0 or (elapsed < 600 and all(previous.get(key) == entry[key]
                                                 for key in ("model", "context", "name"))):
            return False
        sessions[session_id] = entry
        data["sessions"] = sessions
        save_status_data(data, target)
    return True


_EFFORT_LABELS = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "XHigh", "max": "Max"}


def _newer_turn(entry: dict[str, Any], turn: TranscriptTurn | None) -> bool:
    if turn is None or entry.get("prompt_id") == turn.prompt_id:
        return False
    recorded_start = number_or_default(entry.get("turn_started_at"), number_or_default(entry.get("updated_at")))
    return turn.started_at > recorded_start


def format_model(model: str, effort: str = "") -> str:
    """claude-opus-5-5 + high → "Opus 5.5 · High"."""
    text = re.sub(r"\[.*?\]$", "", model.strip())
    match = re.match(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$", text)
    if match:
        family, major, minor = match.groups()
        label = f"{family.capitalize()} {major}" + (f".{minor}" if minor else "")
    else:
        label = text
    parts = [part for part in (label, _EFFORT_LABELS.get(effort.lower(), effort)) if part]
    return " · ".join(parts)


def format_session_model(meta: dict[str, Any], entry: dict[str, Any], transcript: TranscriptState) -> str:
    if transcript.model:
        return format_model(transcript.model, transcript.effort)
    if entry.get("model"):
        return format_model(str(entry["model"]), str(entry.get("effort") or ""))
    return str(meta.get("model") or "")


# ---------------------------------------------------------------- work status

ClaudeRow = SessionRow  # 화면 목록 한 줄 (session_tree.SessionRow)


@dataclass(frozen=True)
class ClaudeStatus:
    working_count: int = 0
    waiting_count: int = 0
    unread_done_count: int = 0
    latest_title: str = ""
    last_completed_at: float = 0.0
    items: tuple[ClaudeRow, ...] = ()  # 부모/폴더 기준 트리를 펼친 목록


def _title(payload: dict[str, Any]) -> str:
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return Path(cwd).name or cwd
    return ""


def record_hook_event(payload: dict[str, Any], *, path: Path | None = None, now: float | None = None) -> dict[str, Any]:
    """Update the Claude status file from one hook payload."""
    event = str(payload.get("hook_event_name") or "").strip()
    target = path or claude_status_path()
    if not event or payload.get("agent_id"):
        return load_status_strict(target)  # subagent events must not change the main session state
    timestamp = time.time() if now is None else now
    with status_file_lock(target, timeout=2.0):
        data = load_status_strict(target)
        session_id = str(payload.get("session_id") or "default").strip() or "default"
        pinned = load_preferences(target.with_name("settings.json")).pinned_sessions
        recorded = data["sessions"].get(session_id)
        recorded = recorded if isinstance(recorded, dict) else {}
        transcript = payload.get("transcript_path")
        if not isinstance(transcript, str):
            transcript = str(recorded.get("transcript") or "")
        parent_id = read_transcript_parent(recorded, session_id, transcript, resolve=True)
        retained = (*pinned, parent_id) if parent_id else pinned
        sessions = prune_claude_sessions(data["sessions"], timestamp, pinned=retained)
        existing = sessions.get(session_id, {})
        # 세션이 작업 중 다른 폴더로 이동해도 처음 폴더 이름을 유지합니다.
        title = str(existing.get("title") or "") or _title(payload)
        prompt = _clean_prompt(payload) or str(existing.get("prompt") or "")
        name = _clean_text(payload.get("session_title"), 24) or str(existing.get("name") or "")

        prompt_id = payload.get("prompt_id")
        prompt_id = prompt_id if isinstance(prompt_id, str) else ""
        prior_prompt_id = existing.get("prompt_id", "")
        previous_update = float(existing.get("updated_at", 0))
        if (event in TOOL_EVENTS or event in ("UserPromptSubmit", "StopFailure")) and timestamp < previous_update:
            return data
        transcript_info = None
        recovered_turn = None
        if event not in ("UserPromptSubmit", "SessionEnd") and prompt_id and prior_prompt_id and prompt_id != prior_prompt_id:
            transcript_info = read_transcript_state(transcript, session_id)
            turn = transcript_info.turn
            if turn is None or turn.prompt_id != prompt_id or not _newer_turn(existing, turn):
                return data  # a delayed event from a different turn
            recovered_turn = turn
            prompt = turn.prompt
        prior_state = "working" if recovered_turn else existing.get("state")
        stored_tools = None if recovered_turn else existing.get("pending_tool_ids")
        pending_tools = [tool for tool in stored_tools if isinstance(tool, str)] if isinstance(stored_tools, list) else []
        waiting_tool = "" if recovered_turn else existing.get("waiting_tool_id", "")
        tool_id = payload.get("tool_use_id")
        tool_id = tool_id if isinstance(tool_id, str) else ""
        reply_preview = ""
        interrupted = False

        if event == "UserPromptSubmit":
            if prompt_id and prompt_id == prior_prompt_id and prior_state in ("waiting", "done", "idle"):
                return data
            state, pending_tools, waiting_tool = "working", [], ""
        elif (event == "Notification" and payload.get("notification_type") == "idle_prompt"
              or event == "StopFailure"
              or event == "PostToolUseFailure" and payload.get("is_interrupt") is True):
            if prior_state not in ("working", "waiting"):
                return data
            if event == "Notification" and timestamp < previous_update:
                return data
            if event == "PostToolUseFailure" and waiting_tool and tool_id != waiting_tool:
                return data
            state, pending_tools, waiting_tool = "idle", [], ""
            interrupted = event != "Notification"
        elif event in TOOL_EVENTS:
            if prior_state in ("done", "idle"):
                return data
            if prior_state == "waiting":
                if event in TOOL_COMPLETION_EVENTS and tool_id and tool_id == waiting_tool:
                    state, waiting_tool = "working", ""
                elif event in TOOL_COMPLETION_EVENTS and tool_id in pending_tools:
                    existing["pending_tool_ids"] = [tool for tool in pending_tools if tool != tool_id]
                    data["sessions"] = sessions
                    save_status_data(data, target)
                    return data
                else:
                    return data
            else:
                state = "working"
            if tool_id:
                pending_tools = [tool for tool in pending_tools if tool != tool_id]
                if event == "PreToolUse":
                    pending_tools.append(tool_id)
        elif event == "Notification" and payload.get("notification_type") in WAITING_NOTIFICATIONS:
            if prior_state in ("done", "idle"):
                return data
            state = "waiting"
            # Claude normally omits the tool ID from permission notifications. Only
            # infer it when exactly one tool call is still awaiting its result.
            if payload.get("notification_type") == "permission_prompt":
                waiting_tool = tool_id or (pending_tools[0] if len(pending_tools) == 1 else "")
            else:
                waiting_tool = ""
        elif event == "Stop":
            if existing.get("interrupted") and not recovered_turn:
                if not existing.get("idle_reason"):
                    return data
                transcript_info = transcript_info or read_transcript_state(transcript, session_id)
                if transcript_info.latest_work_at <= previous_update:
                    return data
            continuing = prompt_id and prompt_id == prior_prompt_id and payload.get("stop_hook_active") is True
            if prior_state == "done" and not continuing:
                return data
            transcript_info = transcript_info or read_transcript_state(transcript, session_id)
            latest_turn = transcript_info.turn
            if latest_turn and latest_turn.prompt_id != prompt_id and _newer_turn(existing, latest_turn):
                return data
            if prior_state == "done":
                if reply_preview := make_reply_preview(payload.get("last_assistant_message")):
                    existing["reply_preview"] = reply_preview
                else:
                    existing.pop("reply_preview", None)
                data["sessions"] = sessions
                save_status_data(data, target)
                return data
            stopped_at = transcript_interruption_at(transcript_info, session_id, prompt_id or prior_prompt_id, previous_update)
            interrupted = stopped_at is not None
            state, pending_tools, waiting_tool = ("idle" if interrupted else "done"), [], ""
            if not interrupted:
                reply_preview = make_reply_preview(payload.get("last_assistant_message"))
        elif event == "SessionEnd":
            if session_id not in sessions:
                return data
            if existing.get("subagent_parent") and (existing.get("state") == "done" or existing.get("interrupted")):
                # Keep the child outcome anchored to its completion or interruption time.
                return data
            has_child = any(entry.get("subagent_parent") == session_id for entry in sessions.values())
            if not has_child and transcript:
                has_child = any(child.state == "working"
                                for child in read_internal_subagents(session_id, transcript, now=timestamp))
            if session_id in pinned or has_child:
                existing["end_reason"] = str(payload.get("reason") or "")
                existing.pop("idle_reason", None)
                existing["state"] = "idle"
                existing["unread_done"] = False
            else:
                sessions.pop(session_id)
            # An ended transcript can still be present during the next discovery pass.
            data["ended_at"] = {sid: when for sid, when in data.get("ended_at", {}).items()
                                if number_or_default(when) > timestamp - SESSION_TTL_SECONDS}
            data["ended_at"][session_id] = timestamp
            data["sessions"] = sessions
            save_status_data(data, target)
            return data
        else:
            return data

        cwd = str(existing.get("cwd") or "") or (payload.get("cwd") if isinstance(payload.get("cwd"), str) else "")
        entry = {"state": state, "updated_at": max(timestamp, previous_update), "unread_done": state == "done", "title": title,
                 "prompt": prompt, "name": name, "cwd": cwd,
                 "started_at": existing.get("started_at") or timestamp,  # 처음 본 시각: 목록 순서 고정용
                 "transcript": transcript}
        if parent_id is not None:
            entry["subagent_parent"] = parent_id
        if interrupted:
            entry["interrupted"] = True
        if event == "StopFailure":
            reason = claude_limit_reason(payload.get("error"), payload.get("error_details"),
                                         payload.get("last_assistant_message"))
            if reason:
                entry["idle_reason"] = reason
        if reply_preview:
            entry["reply_preview"] = reply_preview
        if (state in ("working", "waiting") and entry["transcript"]
                and (event == "UserPromptSubmit" or existing.get("awaiting_transcript"))
                and not os.path.exists(entry["transcript"])):
            entry["awaiting_transcript"] = True
        current_prompt_id = prompt_id or (prior_prompt_id if event != "UserPromptSubmit" else "")
        if current_prompt_id:
            entry["prompt_id"] = current_prompt_id
        turn_started_at = existing.get("turn_started_at")
        if recovered_turn:
            turn_started_at = recovered_turn.started_at
        elif event == "UserPromptSubmit" and (not turn_started_at or not prompt_id or prompt_id != prior_prompt_id):
            turn_started_at = timestamp
        if turn_started_at:
            entry["turn_started_at"] = turn_started_at
        if pending_tools:
            entry["pending_tool_ids"] = pending_tools
        if waiting_tool:
            entry["waiting_tool_id"] = waiting_tool
        model, effort = str(existing.get("model") or ""), str(existing.get("effort") or "")
        if event in ("Stop", "UserPromptSubmit"):  # 응답이 끝날 때(와 새 질문 때) 실제 쓰인 모델·추론 수준을 읽음
            info = transcript_info or read_transcript_state(transcript)
            if info.model:
                model, effort = info.model, info.effort
        if model:
            entry["model"], entry["effort"] = model, effort
        if state == "done":
            data["last_completed_at"] = max(data["last_completed_at"], entry["updated_at"])
        sessions[session_id] = entry
        data["sessions"] = sessions
        save_status_data(data, target)
        return data


def summarize_claude_status(data: dict[str, Any], *, now: float | None = None, meta: dict[str, Any] | None = None,
                            pinned: tuple[str, ...] = (), resolve_transcripts: bool = False,
                            live_sessions: dict[str, dict[str, Any]] | None = None) -> ClaudeStatus:
    timestamp = time.time() if now is None else now
    meta_sessions = (meta or {}).get("sessions") or {}
    live_sessions = live_sessions or {}
    sessions = data.get("sessions")
    if not isinstance(sessions, dict):
        return ClaudeStatus()
    counts = {"working": 0, "waiting": 0, "done": 0}
    latest: dict[str, tuple[float, str]] = {}
    candidates: list[SessionCandidate] = []
    kept = prune_claude_sessions(sessions, timestamp, pinned=pinned, resolve_transcripts=resolve_transcripts)
    for session_id, entry in kept.items():
        state = entry.get("state")
        updated_at = number_or_default(entry.get("updated_at"))
        active = state in counts and timestamp - updated_at <= SESSION_TTL_SECONDS
        if state in ("working", "waiting") and timestamp - updated_at > WORKING_STALE_SECONDS:
            active = False
        if state == "done" and not entry.get("unread_done"):
            active = False
        session_meta = meta_sessions.get(session_id) if isinstance(meta_sessions.get(session_id), dict) else {}
        label = str(entry.get("name") or session_meta.get("name") or entry.get("title") or "")
        folder = str(entry.get("title") or "")
        # 묶음 기준: 대화 기록이 저장되는 프로젝트 폴더(작업 중 cd 해도 바뀌지 않음), 없으면 처음 폴더.
        transcript = str(entry.get("transcript") or "")
        workspace = os.path.dirname(transcript) or str(entry.get("cwd") or folder)
        group_key = os.path.normcase(os.path.normpath(workspace)) if workspace else ""
        live = EMPTY_TRANSCRIPT
        recent_idle = state == "idle" and timestamp - updated_at <= SESSION_TTL_SECONDS
        if resolve_transcripts and (active or recent_idle or session_id in pinned):
            live = read_transcript_state(transcript, session_id)
        prompt = str(entry.get("prompt") or "")
        reply_preview = str(entry.get("reply_preview") or "")
        prompt_id = entry.get("prompt_id")
        start_preview = ""
        turn = live.turn
        if turn and _newer_turn(entry, turn):
            prompt_id, prompt, updated_at = turn.prompt_id, turn.prompt, turn.started_at
            reply_preview = ""
            state, active = "working", not turn.finished and timestamp - updated_at <= WORKING_STALE_SECONDS
        if state == "idle" and entry.get("idle_reason") and live.latest_work_at > updated_at:
            updated_at = live.latest_work_at
            active = (turn is None or not turn.finished) and timestamp - updated_at <= WORKING_STALE_SECONDS
            state = "working" if active else "idle"
            recent_idle = False
        interrupted = state == "idle" and bool(entry.get("interrupted"))
        if state in ("working", "waiting"):
            stopped_at = transcript_interruption_at(live, session_id, prompt_id, updated_at)
            if stopped_at is not None:
                active = False
                interrupted = True
                updated_at = stopped_at
            if active and turn and turn.prompt_id == prompt_id:
                prompt = turn.prompt or prompt
                start_preview = turn.start_preview
        idle_reason = entry.get("idle_reason", "") if state == "idle" and recent_idle else ""
        if (state in ("working", "idle") and live.limit_failure and "end_reason" not in entry
                and updated_at <= live.limit_failure[1] <= timestamp):
            idle_reason, updated_at = live.limit_failure
            state, active = "idle", False
        if active and state == "working" and session_id in live_sessions:
            last_work = max(updated_at, turn.updated_at if turn and turn.prompt_id == prompt_id else 0)
            idle_at = claude_idle_at(live_sessions[session_id], since=last_work, now=timestamp)
            if idle_at is not None:
                state, active, updated_at = "idle", False, idle_at
        parent_id = read_transcript_parent(entry, session_id, transcript, resolve=resolve_transcripts) or ""
        candidate = SessionCandidate(group_key, folder, SessionRow(
            state=state if active else "idle",
            title=display_name(label),
            prompt=prompt,
            reply_preview=reply_preview,
            start_preview=start_preview,
            model=format_session_model(session_meta, entry, live),
            context_percent=int(session_meta["context"]) if isinstance(session_meta.get("context"), (int, float)) else None,
            updated_at=updated_at,
            started_at=number_or_default(entry.get("started_at"), updated_at),
            session_id=session_id,
            interrupted=bool(parent_id and (interrupted or idle_reason)),
            is_subsession=bool(parent_id),
            idle_reason=idle_reason,
        ), active or bool(idle_reason), parent_id, visible_with_parent=bool(parent_id and interrupted),
            completed=state == "done")
        candidates.append(candidate)
        if active and not candidate.terminal_subagent_expired(timestamp):
            counts[state] += 1
            if updated_at >= latest.get(state, (-1.0, ""))[0]:
                latest[state] = (updated_at, display_name(label))
    if resolve_transcripts:
        parents = sorted(
            candidates,
            key=lambda parent: (parent.active or parent.row.session_id in pinned,
                                parent.row.updated_at),
            reverse=True,
        )
        for parent in parents[:INTERNAL_AGENT_PARENT_LIMIT]:
            parent_id = parent.row.session_id
            transcript = str(sessions[parent_id].get("transcript") or "")
            for child in read_internal_subagents(parent_id, transcript, now=timestamp):
                candidates.append(SessionCandidate(parent.group_key, parent.folder, SessionRow(
                    state=child.state, title=child.title, model=format_model(child.model, child.effort),
                    updated_at=child.updated_at, started_at=child.started_at, interrupted=child.interrupted,
                    session_id=f"claude-internal:{parent_id}:{child.agent_id}", is_internal=True,
                ), child.state == "working", parent_id, visible_with_parent=True, completed=child.state == "done"))
    items = build_folder_rows(candidates, pinned, now=timestamp)

    title = ""
    for state in ("waiting", "working", "done"):
        if state in latest:
            title = latest[state][1]
            break
    try:
        last_completed_at = float(data.get("last_completed_at", 0.0))
    except (TypeError, ValueError):
        last_completed_at = 0.0
    return ClaudeStatus(counts["working"], counts["waiting"], counts["done"], title, last_completed_at, tuple(items))


def read_claude_status(path: Path | None = None, *, now: float | None = None, meta_path: Path | None = None,
                       pinned: tuple[str, ...] = (), resolve_transcripts: bool = True,
                       live_sessions_dir: Path | None = None) -> ClaudeStatus:
    meta = load_status_strict(meta_path or (path.with_name("claude-sessions.json") if path else claude_sessions_path()))
    data = load_status_strict(path or claude_status_path())
    live = read_claude_session_metadata(live_sessions_dir) if live_sessions_dir is not None else None
    return summarize_claude_status(data, now=now, meta=meta,
                                   pinned=pinned, resolve_transcripts=resolve_transcripts, live_sessions=live)


def acknowledge_claude_status(
    path: Path | None = None, *, session_id: str | None, through: float, now: float | None = None,
    pinned: tuple[str, ...] = (), resolve_transcripts: bool = False, live_sessions_dir: Path | None = None,
) -> ClaudeStatus:
    """Acknowledge completions through the cutoff and return the updated status."""
    target = path or claude_status_path()
    with status_file_lock(target, timeout=0.04):
        data = load_status_strict(target)
        if acknowledge_completion(data["sessions"], session_id, through):
            save_status_data(data, target)
    live = read_claude_session_metadata(live_sessions_dir) if live_sessions_dir is not None else None
    return summarize_claude_status(data, now=now, meta=load_status_strict(target.with_name("claude-sessions.json")),
                                   pinned=pinned, resolve_transcripts=resolve_transcripts, live_sessions=live)


# ---------------------------------------------------------------- CLI

def _read_stdin() -> dict[str, Any]:
    raw = sys.stdin.buffer.read().decode("utf-8", "replace")
    payload = json.loads(raw) if raw.strip() else {}
    return payload if isinstance(payload, dict) else {}


def _log_error(exc: BaseException) -> None:
    try:
        err_path = _data_dir() / "claude-hook-error.log"
        err_path.parent.mkdir(parents=True, exist_ok=True)
        with err_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__}: {exc}\n")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    mode = args[0] if args else ""
    probe = bool(os.environ.get(PROBE_ENV))  # 앱이 띄운 /usage 조회 실행이면 기록하지 않음
    if mode == "refresh-usage":
        from monitor_app.claude_usage import refresh_usage_from_cli

        try:
            refresh_usage_from_cli()
        except Exception as exc:
            _log_error(exc)
        return 0
    if mode == "statusline" and probe:
        return 0
    if mode == "statusline":
        from monitor_app.claude_usage import format_statusline, record_statusline

        line = ""
        try:
            payload = _read_stdin()
            for record in (record_statusline, record_session_meta):
                try:
                    record(payload)
                except Exception as exc:
                    _log_error(exc)
            line = format_statusline(payload)
        except Exception as exc:
            _log_error(exc)
        sys.stdout.buffer.write(((line or "사용량 정보 없음") + "\n").encode("utf-8"))
        sys.stdout.flush()
        return 0
    if mode == "hook":
        if probe:
            return 0
        try:
            record_hook_event(_read_stdin())
        except Exception as exc:
            _log_error(exc)
        return 0
    sys.stderr.write("usage: claude_status.py statusline|hook\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
