"""Track quota resets and durably reserve one continuation per interrupted turn."""
from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import Executor, Future
import logging
from pathlib import Path
import sqlite3
from threading import Event
import time
from typing import Generic, TypeVar

from monitor_app.monitor_usage import Quota
from monitor_app.session_state import number_or_default
from monitor_app.status_store import load_status_strict, save_status_data, status_file_lock

MAX_SAMPLE_AGE = 600
RESUME_MESSAGE = "중단된 부분부터 이어서 진행해줘."
ResumeTarget = TypeVar("ResumeTarget")


def _blocked_windows(quotas: dict[int, Quota], stopped_at: float, measured_at: float) -> dict[str, int]:
    if abs(measured_at - stopped_at) > MAX_SAMPLE_AGE:
        return {}
    return {str(minutes): window.resets_at for minutes, window in quotas.items()
            if window.remaining == 0 and window.resets_at and window.resets_at > max(stopped_at, measured_at)}


def _reset_confirmed(windows: dict[str, int], quotas: dict[int, Quota], measured_at: float) -> bool:
    return bool(windows) and all(
        isinstance(deadline, int) and deadline <= measured_at
        and (window := quotas.get(int(minutes))) is not None
        and window.resets_at is not None and window.resets_at > measured_at
        for minutes, deadline in windows.items()
    ) and all(window.remaining > 0 for window in quotas.values())


class QuotaAutoResume(ABC, Generic[ResumeTarget]):
    """Track opt-in quota pauses and claim one continuation attempt per interrupted turn."""

    def __init__(self, status_path: Path, executor: Executor, service: str):
        self.status_path = status_path
        self.journal = status_path.with_name(f"{service}-auto-resume.json")
        self.service = service
        self.executor = executor
        self.checks: frozenset[tuple[str, str]] = frozenset()
        self._pending: Future | None = None
        self._observed: tuple | None = None
        self._closing = Event()
        self._retry_after = 0.0

    def close(self) -> None:
        self._closing.set()

    def poll(self, readings: list[Quota], measured_at: float, since: float, status_revision: tuple) -> bool:
        """Queue work on relevant input changes and return whether the visible hints changed."""
        previous = self.checks
        if self._pending is not None and self._pending.done():
            pending, self._pending = self._pending, None
            try:
                activation, checks = pending.result()
            except (OSError, sqlite3.Error, ValueError):
                logging.warning("AUTO_RESUME_READ_RETRY service=%s", self.service, exc_info=True)
                self._observed = None
                self._retry_after = time.monotonic() + 30
            else:
                if since == activation:
                    self.checks = checks
        if not since:
            self.checks = frozenset()
            self._observed = None
        elif self._pending is None and not self._closing.is_set() and time.monotonic() >= self._retry_after:
            snapshot = tuple(readings)
            observation = (since, measured_at, status_revision, snapshot)
            if observation != self._observed:
                self._pending = self.executor.submit(self.observe, snapshot, measured_at, since)
                self._observed = observation
        return self.checks != previous

    def observe(self, readings: tuple[Quota, ...], measured_at: float, since: float) -> tuple:
        """Reconcile stopped turns against a successful account quota reading."""
        checks = set()
        if not since or self._closing.is_set():
            return since, frozenset()
        windows = {q.duration_minutes: q for q in readings if q.duration_minutes and q.duration_minutes > 0}
        fresh = since <= measured_at <= time.time() and time.time() - measured_at <= MAX_SAMPLE_AGE
        fresh = fresh and bool(windows) and len(windows) == len(readings)
        ready = []
        with status_file_lock(self.journal):
            store = load_status_strict(self.journal, require_sessions=True)
            ledger = store["sessions"]
            sessions = self.read_sessions()
            changed = False
            for session_id, entry in sessions.items():
                turn = self.paused_turn(session_id, entry, since) if isinstance(entry, dict) else ""
                if not turn:
                    continue
                key = f"{session_id}:{turn}"
                record = ledger.get(key)
                if record is not None:
                    if record["attempted"]:
                        checks.add((session_id, turn))
                    elif (fresh and record["since"] == since and set(record["durations"]) <= windows.keys()
                          and _reset_confirmed(record["windows"], windows, measured_at)):
                        ready.append((session_id, turn, key))
                elif fresh and (blocked := _blocked_windows(windows, self.pause_time(entry), measured_at)):
                    ledger[key] = {"since": since, "windows": blocked, "durations": list(windows), "attempted": False}
                    changed = True
            if changed:
                save_status_data(store, self.journal)
        for session_id, turn, key in ready:
            if self._resume_once(session_id, turn, key, since, measured_at):
                checks.add((session_id, turn))
        return since, frozenset(checks)

    def _resume_once(self, session_id: str, turn: str, key: str, since: float, measured_at: float) -> bool:
        if self._closing.is_set() or time.time() - measured_at > MAX_SAMPLE_AGE:
            return False
        target = self._prepare(session_id, turn)
        if target is None or not self._still_paused(session_id, turn, target, since):
            return False
        with status_file_lock(self.journal):
            store = load_status_strict(self.journal, require_sessions=True)
            record = store["sessions"][key]
            if record["attempted"]:
                return True
            record["attempted"] = True
            save_status_data(store, self.journal)
            try:
                should_send = self._still_paused(session_id, turn, target, since)
            except (OSError, sqlite3.Error, ValueError):
                should_send = False
            if not should_send:
                # The CLI was never invoked, so this is not an ambiguous send.
                record["attempted"] = False
                save_status_data(store, self.journal)
                return False
        self._send(target, session_id)
        return True

    def read_sessions(self) -> dict:
        return load_status_strict(self.status_path, attempts=1, require_sessions=True)["sessions"]

    def pause_time(self, entry: dict) -> float:
        return number_or_default(entry.get("updated_at"))

    @abstractmethod
    def paused_turn(self, session_id: str, entry: dict, since: float) -> str:
        """Return the interrupted turn only when the monitor's record is eligible."""

    @abstractmethod
    def _prepare(self, session_id: str, turn: str) -> ResumeTarget | None:
        """Resolve this provider's trusted local continuation target."""

    @abstractmethod
    def _still_paused(self, session_id: str, turn: str, target: ResumeTarget, since: float) -> bool:
        """Recheck the provider's latest turn before submitting a continuation."""

    @abstractmethod
    def _send(self, target: ResumeTarget, session_id: str) -> None:
        """Send exactly one continuation request to the identified session."""
