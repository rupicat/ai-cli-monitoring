"""Merge local CLI discoveries into the same locked records consumed by the monitor."""
from __future__ import annotations

from pathlib import Path
import time

from monitor_app import antigravity_session_recovery, claude_session_recovery, codex_session_recovery
from monitor_app.claude_status import prune_claude_sessions
from monitor_app.codex_session_store import prune_codex_sessions
from monitor_app.monitor_preferences import load_preferences
from monitor_app.session_state import SESSION_TTL_SECONDS, number_or_default, prune_sessions_by_age
from monitor_app.status_store import load_status_strict, save_status_data, status_file_lock


class PendingTranscript(Exception):
    """A CLI published its index before finishing a transcript write."""


def _can_replace(old: dict, entry: dict) -> bool:
    if not old:
        return True
    if number_or_default(entry.get("updated_at")) <= number_or_default(old.get("updated_at")):
        return False
    if old.get("state") not in ("waiting", "done", "idle"):
        return True
    for field in ("turn_id", "prompt_id", "turn_input_step"):
        if old.get(field) is not None and entry.get(field) is not None and old[field] != "":
            if old[field] != entry[field]:
                return True
            break
    else:
        if number_or_default(entry.get("turn_started_at")) > number_or_default(old.get("updated_at")):
            return True
    # A later flush of an existing turn cannot reopen a dismissed completion or clear approval.
    return old.get("state") == "waiting" and (
        entry.get("state") == "done" or (entry.get("state") == "idle" and any(
            entry.get(field) for field in ("interrupted", "idle_reason", "turn_failed")
        ))
    )


def _adds_antigravity_idle_reason(old: dict, entry: dict) -> bool:
    if not (old.get("state") == entry.get("state") == "idle"
            and old.get("termination_reason") == entry.get("termination_reason") == "ERROR"
            and not old.get("idle_reason") and entry.get("idle_reason")):
        return False
    old_step, new_step = old.get("turn_input_step"), entry.get("turn_input_step")
    if type(old_step) is int and type(new_step) is int:
        return old_step == new_step
    started = number_or_default(old.get("turn_started_at"))
    return started > 0 and started == number_or_default(entry.get("turn_started_at"))


def recover(provider: str, path: Path, home: Path, since: float,
            changed: set[Path] | None = None) -> int:
    """Keep CLI I/O outside the lock and discard any result superseded during the read."""
    known = load_status_strict(path, require_sessions=True)["sessions"]
    pending = set()
    if provider == "claude":
        found = claude_session_recovery.discover(home, since, known, changed=changed)
    elif provider == "codex":
        found = codex_session_recovery.discover(home, since, known, pending=pending)
    else:
        found = antigravity_session_recovery.discover(home, since, known, pending=pending)
    if not found:
        if pending:
            raise PendingTranscript
        return 0

    count = 0
    with status_file_lock(path):
        data = load_status_strict(path, require_sessions=True)
        sessions = data["sessions"]
        cutoff = time.time() - SESSION_TTL_SECONDS
        for sid, entry in found.items():
            old = sessions.get(sid, {})
            if sessions.get(sid) != known.get(sid):
                # Concurrent metadata enrichment should survive, but a hook or click wins.
                previous = known.get(sid)
                if not previous or not old:
                    continue
                changed = {key for key in old.keys() | previous.keys() if old.get(key) != previous.get(key)}
                if changed - {"name", "title", "model", "reasoning_effort", "reasoning_effort_model"}:
                    continue
                entry = dict(entry, **{key: old[key] for key in changed if key in old})
            updated = number_or_default(entry.get("updated_at"))
            if updated < cutoff:
                continue
            if provider == "antigravity" and _adds_antigravity_idle_reason(old, entry):
                sessions[sid] = dict(old, idle_reason=entry["idle_reason"])
                count += 1
                continue
            if not _can_replace(old, entry):
                continue
            if provider == "claude" and updated <= number_or_default(data.get("ended_at", {}).get(sid)):
                continue
            sessions[sid] = entry
            if entry.get("unread_done") and entry.get("state") == "done":
                data["last_completed_at"] = max(data["last_completed_at"], updated)
            count += 1
        if count:
            prefs = load_preferences(path.with_name("settings.json"))
            now = time.time()
            if provider == "claude":
                sessions = prune_claude_sessions(sessions, now, pinned=prefs.pinned_sessions)
            elif provider == "codex":
                sessions = prune_codex_sessions(sessions, now, pinned=prefs.gpt_pinned_sessions)
            else:
                sessions = prune_sessions_by_age(sessions, now, pinned=prefs.ag_pinned_sessions, parent_key="parent_id")
            data["sessions"] = sessions
            save_status_data(data, path)
    if pending:
        raise PendingTranscript
    return count
