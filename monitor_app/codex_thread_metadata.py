"""Enrich persisted Codex sessions with App Server thread metadata."""
from __future__ import annotations

import logging
from pathlib import Path
import time
from typing import Any, Callable

from monitor_app.codex_app_server import CodexConnectionError
from monitor_app.codex_session_store import prune_codex_sessions, record_text, record_timestamp, read_codex_data
from monitor_app.monitor_preferences import load_preferences
from monitor_app.status_store import save_status_data, status_file_lock


class CodexThreadMetadata:
    """Enrich tracked sessions in small batches on the existing usage-refresh worker."""

    def __init__(self) -> None:
        self.checked: dict[str, float] = {}

    def refresh(self, read_thread: Callable[[str], dict[str, Any] | None], path: Path) -> None:
        timestamp = time.time()
        data = read_codex_data(path)
        pinned = load_preferences(path.with_name("settings.json")).gpt_pinned_sessions
        sessions = prune_codex_sessions(data["sessions"], timestamp, pinned=pinned)
        self.checked = {sid: when for sid, when in self.checked.items() if sid in sessions}
        pending = sorted(sessions, key=lambda sid: (self.checked.get(sid, 0), -record_timestamp(sessions[sid].get("updated_at"))))
        updates: dict[str, dict[str, Any] | None] = {}
        connection_error: CodexConnectionError | None = None
        deadline = time.monotonic() + 1.0
        for session_id in pending[:8]:
            if time.monotonic() >= deadline:
                break
            self.checked[session_id] = timestamp
            previous = sessions[session_id]
            try:
                meta = read_thread(session_id)
            except CodexConnectionError as exc:
                self.checked.pop(session_id, None)
                connection_error = exc
                break
            except (OSError, RuntimeError) as exc:
                logging.debug("Codex thread metadata unavailable for %s: %s", session_id, exc)
                continue
            if meta is not None:
                changes = {}
                if record_text(meta.get("threadSource")):
                    changes["thread_source"] = record_text(meta["threadSource"])
                # Group by the thread workspace. The first hook may have a different working directory.
                cwd = record_text(meta.get("cwd"))
                if cwd:
                    changes["cwd"] = cwd
                if "name" in meta:
                    changes["name"] = record_text(meta["name"])
                if "forkedFromId" in meta:
                    changes["forked_from"] = record_text(meta["forkedFromId"])
                if "reasoningEffort" in meta:
                    effort = record_text(meta["reasoningEffort"])
                    model = record_text(meta.get("model")) or record_text(previous.get("model"))
                    changes.update(reasoning_effort=effort, reasoning_effort_model=model if effort else "")
                if any(value != record_text(previous.get(key)) for key, value in changes.items()):
                    updates[session_id] = changes
            elif self._missing_transcript(previous, timestamp):
                updates[session_id] = None

        try:
            if updates or len(sessions) != len(data["sessions"]):
                self._apply_updates(path, sessions, updates, timestamp)
        finally:
            if connection_error is not None:
                raise connection_error

    @staticmethod
    def _apply_updates(path: Path, sessions: dict[str, dict[str, Any]],
                       updates: dict[str, dict[str, Any] | None], timestamp: float) -> None:
        with status_file_lock(path):
            data = read_codex_data(path, attempts=8)
            before = data["sessions"]
            pinned = load_preferences(path.with_name("settings.json")).gpt_pinned_sessions
            merged = prune_codex_sessions(before, timestamp, pinned=pinned)
            changed = len(merged) != len(before)
            for session_id, meta in updates.items():
                if session_id not in merged:
                    continue
                entry = merged[session_id]
                previous = sessions[session_id]
                if meta is None:
                    if entry == previous and CodexThreadMetadata._missing_transcript(entry, timestamp):
                        del merged[session_id]
                        changed = True
                    continue
                turn = record_text(previous.get("turn_id"))
                effort_keys = ("reasoning_effort", "reasoning_effort_model")
                effort_context = (*effort_keys, "model", "exec_reasoning_effort", "exec_reasoning_effort_model")
                if (turn != record_text(entry.get("turn_id"))
                        or (not turn and entry.get("updated_at") != previous.get("updated_at"))
                        or any(entry.get(key) != previous.get(key) for key in effort_context)):
                    # Thread titles and workspace can still be used after a new turn starts.
                    meta = {key: value for key, value in meta.items() if key not in effort_keys}
                updated = {**entry, **meta}
                if updated != entry:
                    merged[session_id] = updated
                    changed = True
            if changed:
                data["sessions"] = merged
                save_status_data(data, path)

    @staticmethod
    def _missing_transcript(entry: dict[str, Any], timestamp: float) -> bool:
        transcript = record_text(entry.get("transcript"))
        # An unsaved or newly opened thread may not yet be readable from another server.
        if not transcript or timestamp - record_timestamp(entry.get("updated_at")) < 60:
            return False
        try:
            Path(transcript).stat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return False
