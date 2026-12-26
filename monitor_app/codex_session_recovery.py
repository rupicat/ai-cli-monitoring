"""Recover session activity from Codex's on-disk records."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import json
import logging
import ntpath
import os
from pathlib import Path
import sqlite3
import time
from typing import Any

from monitor_app.app_storage import comparable_local_path
from monitor_app.codex_session_store import (
    APP_GENERATED_PREVIEW, is_background_request,
    codex_prompt_preview, prune_codex_sessions,
    read_codex_data, record_model_effort, record_text, record_timestamp, retain_codex_session,
)
from monitor_app.provider_limits import codex_limit_reason
from monitor_app.session_reply import make_reply_preview, make_start_preview
from monitor_app.session_state import WORKING_STALE_SECONDS
from monitor_app.status_store import save_status_data, status_file_lock


SUBAGENT_HISTORY_SECONDS = 3600


def transcript_records(transcript: str, *, include_details: bool = False):
    """Yield recent session records newest first, using a bounded read."""
    if not transcript:
        return
    try:
        with Path(transcript).open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            limit = max(0, end - 4 * 1024 * 1024)
            partial = b""
            while end > limit:
                start = max(limit, end - 256 * 1024)
                stream.seek(start)
                lines = (stream.read(end - start) + partial).split(b"\n")
                partial = lines.pop(0) if start else b""
                for line in reversed(lines):
                    prefix = line[:256]
                    if b'"event_msg"' not in prefix and not (
                        include_details and (b'"turn_context"' in prefix or (
                            b'"response_item"' in prefix and (b'"user"' in prefix or _is_commentary_line(line))
                        ))
                    ):
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict) and isinstance(record.get("payload"), dict):
                        yield record
                end = start
    except OSError:
        return


def _is_commentary_line(line: bytes) -> bool:
    prefix = line[:256]
    candidate = (b'"response_item"' in prefix and b'"assistant"' in prefix
                 or b'"event_msg"' in prefix and b'"agent_message"' in prefix)
    return candidate and b'"commentary"' in line


def _commentary_preview(record: dict) -> str:
    payload = record["payload"]
    if payload.get("phase") != "commentary":
        return ""
    if record.get("type") == "event_msg" and payload.get("type") == "agent_message":
        return make_start_preview(payload.get("message"))
    if (record.get("type") == "response_item" and payload.get("type") == "message"
            and payload.get("role") == "assistant" and payload.get("recipient") in (None, "all")
            and isinstance(payload.get("content"), list)):
        return make_start_preview(" ".join(part["text"] for part in payload["content"] if isinstance(part, dict)
                                           and part.get("type") == "output_text" and isinstance(part.get("text"), str)))
    return ""


def turn_event(record: dict) -> tuple[str, str, float] | None:
    if record.get("type") != "event_msg":
        return None
    payload = record["payload"]
    turn = record_text(payload.get("turn_id"))
    kind = payload.get("type")
    if not turn or kind not in ("task_started", "task_complete", "turn_aborted"):
        return None
    timestamp = _event_time(record)
    return (turn, kind, timestamp) if timestamp is not None else None


def _event_time(record: dict) -> float | None:
    try:
        return datetime.fromisoformat(record_text(record.get("timestamp")).replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _terminal_error(record: dict) -> tuple[str, str, float] | None:
    payload = record["payload"]
    if record.get("type") != "event_msg" or payload.get("will_retry") or payload.get("willRetry"):
        return None
    if payload.get("type") == "error":
        detail = payload.get("error", payload)
    elif payload.get("type") == "task_complete":
        detail = payload.get("error")
    else:
        return None
    timestamp = _event_time(record)
    if timestamp is None or not detail:
        return None
    info = detail.get("codex_error_info", detail.get("codexErrorInfo")) if isinstance(detail, dict) else None
    return record_text(payload.get("turn_id")), codex_limit_reason(info), timestamp


def latest_turn_event(transcript: str) -> tuple[str, str, float] | None:
    return next((event for record in transcript_records(transcript) if (event := turn_event(record))), None)


def _transcript_update(entry: dict[str, Any], transcript: str) -> dict[str, Any]:
    event = None
    context = None
    prompt = ""
    reply_preview = ""
    first_commentary = ""
    found_start = False
    failure = None
    failure_at_end = False
    final_reply_seen = False
    for record in transcript_records(transcript, include_details=True):
        payload = record["payload"]
        if lifecycle := turn_event(record):
            if event is None:
                event = lifecycle
                if lifecycle[1] != "task_started":
                    first_commentary = ""  # Ignore messages outside this completed or interrupted turn.
                if lifecycle[1] == "task_complete":
                    reply_preview = make_reply_preview(payload.get("last_agent_message"))
                    if terminal := _terminal_error(record):
                        failure, failure_at_end = terminal, True
                    elif reply_preview:
                        failure, final_reply_seen = None, True
            if lifecycle[0] != event[0]:
                break
            if lifecycle[1] == "task_started":
                found_start = True
                break
        elif record.get("type") == "event_msg" and payload.get("type") == "error":
            if failure is None and not final_reply_seen:
                failure = _terminal_error(record)
        elif record.get("type") == "event_msg" and payload.get("type") == "agent_message":
            if payload.get("phase") == "final_answer":
                final_reply_seen = True
            elif preview := _commentary_preview(record):
                first_commentary = preview
        elif preview := _commentary_preview(record):
            first_commentary = preview  # Records arrive newest first.
        elif record.get("type") == "turn_context" and context is None:
            context = payload
        elif record.get("type") == "response_item" and payload.get("role") == "user" and not prompt:
            content = payload.get("content")
            if isinstance(content, list):
                prompt = codex_prompt_preview({"prompt": "\n".join(
                    item["text"] for item in content if isinstance(item, dict) and item.get("type") == "input_text"
                    and isinstance(item.get("text"), str)
                )})
    if event is None:
        return {}
    turn, kind, timestamp = event
    failed = False
    idle_reason = ""
    if failure and (kind != "turn_aborted" or failure[1]):
        failure_turn, reason, failure_at = failure
        same_turn = (failure_turn == turn if failure_turn else
                     failure_at >= timestamp if kind == "task_started" else found_start and failure_at <= timestamp)
        if failure_at_end or same_turn:
            failed, idle_reason = True, reason
            timestamp = max(timestamp, failure_at)
    previous_at = record_timestamp(entry.get("updated_at"))
    same_turn = turn == entry.get("turn_id")
    new_turn = not same_turn and timestamp > previous_at
    active = entry.get("state") in ("working", "waiting")
    state = "idle" if failed else {"task_started": "working", "task_complete": "done", "turn_aborted": "idle"}[kind]
    changes: dict[str, Any] = {}
    if new_turn or (same_turn and active and state != "working" and timestamp >= previous_at):
        changes.update(state=state, turn_id=turn, updated_at=timestamp, unread_done=state == "done",
                       interrupted=not failed and kind == "turn_aborted", pending_requests=[],
                       idle_reason=idle_reason, turn_failed=failed)
    elif same_turn and failed and entry.get("state") in ("idle", "done") and not entry.get("interrupted"):
        changes.update(state="idle", unread_done=False, idle_reason=idle_reason, turn_failed=True)
    if failed and "state" in changes:
        changes.update(reply_preview="", start_preview="")
    if new_turn:
        changes.update(prompt="", start_preview="", reply_preview="", reasoning_effort="", reasoning_effort_model="",
                       exec_reasoning_effort="",
                       exec_reasoning_effort_model="", transcript_recovered=True)
    if found_start and first_commentary and (new_turn or (turn == entry.get("turn_id") and not entry.get("start_preview"))):
        changes["start_preview"] = first_commentary
    if reply_preview and state == "done":
        if new_turn or (turn == entry.get("turn_id") and not entry.get("reply_preview")
                        and not entry.get("interrupted") and changes.get("state", entry.get("state")) == "done"):
            changes["reply_preview"] = reply_preview
    recover_details = new_turn or (turn == entry.get("turn_id") and entry.get("transcript_recovered"))
    if recover_details:
        if prompt:
            changes["prompt"] = prompt
    if context and context.get("turn_id") == turn and (model := record_text(context.get("model"))):
        effort = record_text(context.get("effort"))
        current_model, current_effort = record_model_effort(entry)
        missing_effort = turn == entry.get("turn_id") and model == current_model and not current_effort and bool(effort)
        if recover_details or missing_effort:
            changes.update(model=model, reasoning_effort=effort, reasoning_effort_model=model if effort else "")
    return {key: value for key, value in changes.items() if entry.get(key) != value}


def latest_codex_failure(transcript: str, turn_id: str) -> str | None:
    """Read the failure of the terminal hook's turn, if the rollout confirms one."""
    activity = _transcript_update({}, transcript)
    if activity.get("turn_failed") and turn_id and activity.get("turn_id") == turn_id:
        return activity.get("idle_reason", "")
    return None


def _file_stamp(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_mtime_ns, info.st_size, info.st_dev, info.st_ino


def _new_transcript_details(path: str, previous: tuple, current: tuple, *, need_commentary: bool) -> bool:
    """Reuse a checked transcript when appended JSONL contains no turn details."""
    _, old_size, *old_identity = previous
    _, new_size, *new_identity = current
    growth = new_size - old_size
    if old_identity != new_identity or not old_size or not 0 < growth < 4 * 1024 * 1024:
        return True
    try:
        with Path(path).open("rb") as stream:
            stream.seek(old_size - 1)
            if stream.read(1) != b"\n":
                return True
            suffix = stream.read(growth)
    except OSError:
        return True
    if len(suffix) != growth or not suffix.endswith(b"\n"):
        return True
    for line in suffix.splitlines():
        prefix = line[:256]
        if need_commentary and _is_commentary_line(line):
            return True
        if b'"turn_context"' in prefix or (b'"response_item"' in prefix and b'"user"' in prefix):
            return True
        if b'"event_msg"' in prefix and any(kind in line for kind in (b'"task_started"', b'"task_complete"', b'"turn_aborted"', b'"error"')):
            return True
    return False


def _state_database(codex_home: Path) -> Path | None:
    databases = [path for path in codex_home.glob("state_*.sqlite")
                 if path.stem.removeprefix("state_").isdigit()]
    return max(databases, key=lambda path: int(path.stem.removeprefix("state_")), default=None)


def _matches_session(transcript: str, session_id: str) -> bool:
    try:
        with Path(transcript).open("rb") as stream:
            header = json.loads(stream.readline(512 * 1024))
    except (OSError, ValueError):
        return False
    meta = header.get("payload") if isinstance(header, dict) and header.get("type") == "session_meta" else None
    return isinstance(meta, dict) and meta.get("id") == session_id


def resumable_codex_rollout(codex_home: Path, session_id: str) -> str:
    """Find the indexed rollout for an unarchived interactive conversation."""
    database = _state_database(codex_home)
    if database is None:
        return ""
    query = """
        SELECT t.rollout_path FROM threads t
        WHERE t.id = ? AND t.archived = 0 AND t.attached_thread_parent_id IS NULL
          AND t.source IN ('vscode', 'app-server')
          AND t.thread_source = 'user'
          AND NOT EXISTS (SELECT 1 FROM thread_spawn_edges e WHERE e.child_thread_id = t.id)
    """
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=.025)) as connection:
        row = connection.execute(query, (session_id,)).fetchone()
    if not row or not row[0]:
        return ""
    transcript = Path(row[0]).resolve()
    sessions = comparable_local_path((codex_home / "sessions").resolve())
    if (comparable_local_path(transcript).is_relative_to(sessions)
            and _matches_session(str(transcript), session_id)):
        return str(transcript)
    return ""


def is_latest_quota_failure(transcript: str, turn_id: str) -> bool:
    """Require the quota failure to remain the latest turn with no later user input."""
    for record in transcript_records(transcript, include_details=True):
        payload = record["payload"]
        if (record["type"] == "event_msg" and payload.get("type") == "user_message"
                or record["type"] == "response_item" and payload.get("role") == "user"
                or record["type"] == "turn_context" and payload.get("turn_id") not in (None, "", turn_id)):
            return False
        if event := turn_event(record):
            return event[:2] == (turn_id, "task_complete") and latest_codex_failure(transcript, turn_id) == "quota_exhausted"
    return False


def discover(home: Path, since: float, known: dict[str, dict], *,
             pending: set[Path] | None = None) -> dict[str, dict]:
    """Find recent independent Codex turns that the monitor's hooks did not record."""
    override = os.environ.get("CODEX_HOME") if home == Path.home() else None
    codex_home = Path(override).expanduser() if override else home / ".codex"
    database = _state_database(codex_home)
    if database is None:
        return {}

    # Keep SQLite on the recent-time index instead of scanning the archive-status index.
    query = """
        SELECT t.id, t.rollout_path, t.created_at, t.cwd, t.name, t.thread_source,
               t.model, t.reasoning_effort, substr(t.first_user_message, 1, 64), t.updated_at
        FROM threads t
        WHERE t.updated_at >= ? AND +t.archived = 0 AND t.attached_thread_parent_id IS NULL
          AND t.source <> 'subagent' AND t.source NOT LIKE '{"subagent":%'
          AND coalesce(t.thread_source, '') NOT IN ('subagent', 'guardian_review')
          AND NOT EXISTS (SELECT 1 FROM thread_spawn_edges e WHERE e.child_thread_id = t.id)
        ORDER BY t.updated_at DESC, t.id DESC LIMIT 64
    """
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=.025)) as connection:
        rows = list(connection.execute(query, (int(since),)))

    sessions = {}
    memories = ntpath.normcase(ntpath.normpath(str(codex_home / "memories")))
    for sid, path, created, cwd, name, source, model, effort_from_index, first_prompt, indexed_at in rows:
        previous = known.get(sid, {})
        transcript = record_text(path)
        if (not transcript or previous.get("transcript") == transcript
                or previous.get("subagent_parent") or is_background_request(previous)):
            continue  # The existing transcript tracker already reconciles indexed hooks.

        recent = record_timestamp(indexed_at) > time.time() - 60
        if not _matches_session(transcript, sid):
            if pending is not None and recent:
                pending.add(Path(transcript))
            continue
        changes = _transcript_update(previous, transcript)
        updated_at = record_timestamp(changes.get("updated_at", previous.get("updated_at")))
        if updated_at < since or not ("state" in changes or "turn_id" in changes):
            if pending is not None and recent and not previous:
                pending.add(Path(transcript))
            continue

        prompt = record_text(changes.get("prompt", previous.get("prompt"))) or record_text(first_prompt)
        workspace = ntpath.normcase(ntpath.normpath(record_text(cwd))).removeprefix("\\\\?\\")
        if prompt.startswith(APP_GENERATED_PREVIEW) or (
            prompt.startswith("## Memory Writing Agent: Phase")
            and workspace == memories and not record_text(source)
        ):
            continue

        previous_model, previous_effort = record_model_effort(previous)
        indexed_model = record_text(model)
        model = record_text(changes.get("model")) or indexed_model or previous_model
        effort = record_text(changes.get("reasoning_effort"))
        if not effort and model == indexed_model:
            effort = record_text(effort_from_index)
        if not effort and "reasoning_effort" not in changes and model == previous_model:
            effort = previous_effort
        entry = {
            **previous, **changes, "transcript": transcript,
            "cwd": record_text(cwd) or record_text(previous.get("cwd")),
            "name": record_text(name) or record_text(previous.get("name")),
            "thread_source": record_text(source) or record_text(previous.get("thread_source")),
            "model": model, "reasoning_effort": effort, "reasoning_effort_model": model if effort else "",
            "started_at": record_timestamp(previous.get("started_at")) or record_timestamp(created),
            "updated_at": updated_at,
        }
        entry.pop("waiting_id", None)
        entry.pop("waiting_tool", None)
        sessions[sid] = entry
    return sessions


class CodexSubagentTracker:
    """Read child relationships from Codex's local index without mutating it."""

    def __init__(self, codex_home: Path | None = None) -> None:
        self.codex_home = codex_home or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self.entries: dict[str, dict[str, Any]] = {}
        self.next_check = 0.0
        self.activity: dict[str, tuple[tuple, dict[str, Any]]] = {}

    def refresh(self, data: dict[str, Any], pinned: tuple[str, ...]) -> bool:
        monotonic = time.monotonic()
        if monotonic < self.next_check:
            return False
        self.next_check = monotonic + 3.0
        now = time.time()
        known_parents = {entry["subagent_parent"] for entry in self.entries.values()}
        retained = (*pinned, *known_parents)
        parents = [sid for sid, entry in prune_codex_sessions(data["sessions"], now, pinned=retained).items()
                   if not is_background_request(entry) and (sid in retained
                       or now - record_timestamp(entry.get("updated_at")) <= SUBAGENT_HISTORY_SECONDS)]
        try:
            rows = self._read_index(parents, pinned, now)
        except (OSError, sqlite3.Error):
            logging.debug("CODEX_SUBAGENT_INDEX_RETRY")
            return False
        entries = {}
        for sid, parent, nickname, agent_path, model, effort, cwd, transcript, created, updated, edge in rows:
            activity = self._read_activity(sid, record_text(transcript))
            task_name = record_text(agent_path).rstrip("/").rpartition("/")[2]
            title = " ".join(task_name.replace("_", " ").replace("-", " ").split())
            name = title[:1].upper() + title[1:] if title and task_name != "root" else record_text(nickname) or "Subagent"
            state = activity.get("state", "idle")
            interrupted = bool(activity.get("interrupted"))
            indexed_at = record_timestamp(updated)
            updated_at = activity.get("updated_at", indexed_at)
            if edge == "closed" and state == "working":
                state = "idle"
                interrupted = True
                updated_at = max(updated_at, indexed_at)
            actual_model = record_text(activity.get("model")) or record_text(model)
            actual_effort = record_text(activity.get("reasoning_effort"))
            if not actual_effort and actual_model == record_text(model):
                actual_effort = record_text(effort)
            entries[sid] = {
                "subagent_parent": parent, "name": name, "cwd": cwd, "state": state, "turn_id": record_text(activity.get("turn_id")),
                "interrupted": interrupted,
                "idle_reason": record_text(activity.get("idle_reason")),
                "model": actual_model,
                "reasoning_effort": actual_effort, "reasoning_effort_model": actual_model,
                "started_at": record_timestamp(created), "updated_at": updated_at,
                "reply_preview": record_text(activity.get("reply_preview")),
                "start_preview": record_text(activity.get("start_preview")),
            }
        self.activity = {sid: item for sid, item in self.activity.items() if sid in entries}
        changed = entries != self.entries
        self.entries = entries
        return changed

    def _database(self) -> Path | None:
        return _state_database(self.codex_home)

    def completed_subagents(self, session_ids: tuple[str, ...]) -> frozenset[str]:
        """Identify completed children regardless of the display cache and retention limits."""
        known = frozenset(self.entries).intersection(session_ids)
        pending = tuple(sid for sid in session_ids if sid not in known)
        if not pending:
            return known
        database = self._database()
        if database is None:
            return known
        slots = ",".join("?" for _ in pending)
        try:
            with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=.025)) as connection:
                rows = connection.execute(
                    f"SELECT child_thread_id FROM thread_spawn_edges WHERE child_thread_id IN ({slots})",
                    pending,
                )
                return known.union(row[0] for row in rows)
        except (OSError, sqlite3.Error):
            logging.debug("CODEX_SUBAGENT_COMPLETION_INDEX_RETRY")
            return known

    def _read_index(self, parents: list[str], pinned: tuple[str, ...], now: float) -> list[tuple]:
        if not parents and not pinned:
            return []
        database = self._database()
        if database is None:
            return []
        parent_slots = ",".join("?" for _ in (parents or [""]))
        pin_slots = ",".join("?" for _ in (pinned or ("",)))
        # Only IDs are bound. The interpolated text consists of SQL placeholders.
        query = f"""
            SELECT * FROM (
                SELECT t.id, e.parent_thread_id, t.agent_nickname, t.agent_path, t.model,
                       t.reasoning_effort, t.cwd, t.rollout_path, t.created_at, t.updated_at, e.status,
                       ROW_NUMBER() OVER (
                           PARTITION BY e.parent_thread_id ORDER BY t.updated_at DESC, t.id
                       ) AS rank
                FROM thread_spawn_edges e JOIN threads t ON t.id = e.child_thread_id
                WHERE t.archived = 0 AND (
                    (e.parent_thread_id IN ({parent_slots}) AND t.updated_at >= ?)
                    OR t.id IN ({pin_slots})
                )
            ) WHERE rank <= 8 OR id IN ({pin_slots})
        """
        args = [*(parents or [""]), now - WORKING_STALE_SECONDS, *(pinned or ("",)), *(pinned or ("",))]
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=.025)) as connection:
            return [row[:-1] for row in connection.execute(query, args)]

    def _read_activity(self, sid: str, transcript: str) -> dict[str, Any]:
        if not transcript:
            return {}
        try:
            stat = Path(transcript).stat()
        except OSError:
            return {}
        stamp = (transcript, *_file_stamp(stat))
        previous, activity = self.activity.get(sid, ((), {}))
        if previous == stamp:
            return activity
        same_file = bool(previous and previous[0] == transcript and previous[-2:] == stamp[-2:]
                         and previous[2] <= stamp[2])
        if not same_file or _new_transcript_details(transcript, previous[1:], stamp[1:],
                                                    need_commentary=not activity.get("start_preview")):
            recovered = _transcript_update({}, transcript)
            if same_file and not recovered:
                # Large tool output can push every lifecycle record outside the scan.
                recovered = activity
            elif same_file and activity.get("start_preview") and recovered.get("turn_id") == activity.get("turn_id"):
                recovered["start_preview"] = activity["start_preview"]
            activity = recovered
        self.activity[sid] = (stamp, activity)
        return activity


class CodexSessionTracker:
    """Recover missed lifecycle hooks during the existing session display refresh."""

    def __init__(self, codex_home: Path | None = None) -> None:
        self.checked: dict[str, tuple] = {}
        self.next_idle_check = 0.0
        home = codex_home or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        self._index = home / "session_index.jsonl"
        self._index_key: tuple | None = None
        self._index_names: dict[str, str] = {}

    def _missing_names(self, sessions: dict, now: float) -> dict[str, str]:
        missing = frozenset(sid for sid, entry in sessions.items()
                            if entry.get("state") in ("working", "waiting") and not record_text(entry.get("name"))
                            and retain_codex_session(entry, now))
        if not missing:
            return {}
        try:
            key = (missing, *_file_stamp(self._index.stat()))
            if key == self._index_key:
                return self._index_names
            names = {}
            with self._index.open(encoding="utf-8-sig", errors="replace") as stream:
                for line in stream:
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(record, dict) and isinstance(record.get("id"), str) and record["id"] in missing:
                        names[record["id"]] = record_text(record.get("thread_name"))
        except OSError:
            return {}
        self._index_names = {sid: name for sid, name in names.items() if name}
        self._index_key = key
        return self._index_names

    @staticmethod
    def _stamp(entry: dict) -> tuple | None:
        transcript = record_text(entry.get("transcript"))
        if not transcript:
            return None
        try:
            status = Path(transcript).stat()
        except OSError:
            return None
        return (transcript, entry.get("turn_id"), entry.get("updated_at"), entry.get("state"),
                record_model_effort(entry), *_file_stamp(status))

    def reconcile(self, path: Path, snapshot: dict[str, Any]) -> dict[str, Any] | None:
        checked = {}
        updates = {}
        now = time.time()
        monotonic = time.monotonic()
        check_idle = monotonic >= self.next_idle_check
        if check_idle:
            self.next_idle_check = monotonic + 2.0
        for sid, entry in snapshot["sessions"].items():
            if not retain_codex_session(entry, now):
                continue
            if not check_idle and entry.get("state") not in ("working", "waiting"):
                if sid in self.checked:
                    checked[sid] = self.checked[sid]
                continue
            stamp = self._stamp(entry)
            if stamp is None:
                continue
            previous = self.checked.get(sid)
            if stamp != previous:
                check = (previous is None or previous[:-4] != stamp[:-4]
                         or _new_transcript_details(stamp[0], previous[-4:], stamp[-4:],
                                                    need_commentary=not entry.get("start_preview")))
                if check and (changes := _transcript_update(entry, stamp[0])):
                    updates[sid] = (stamp, changes)
                    continue
            checked[sid] = stamp
        self.checked = checked
        names = self._missing_names(snapshot["sessions"], now)
        if not updates and not names:
            return None

        with status_file_lock(path, timeout=0.04):
            data = read_codex_data(path)
            changed = False
            for sid, name in names.items():
                entry = data["sessions"].get(sid)
                if entry and entry.get("state") in ("working", "waiting") and not record_text(entry.get("name")):
                    entry["name"] = name
                    changed = True
            for sid, (stamp, changes) in updates.items():
                entry = data["sessions"].get(sid)
                if not isinstance(entry, dict) or self._stamp(entry) != stamp:
                    continue
                entry.update(changes)
                if changes.get("unread_done"):
                    data["last_completed_at"] = max(record_timestamp(data.get("last_completed_at")), entry["updated_at"])
                changed = True
            if changed:
                save_status_data(data, path)
                return data
        return None
