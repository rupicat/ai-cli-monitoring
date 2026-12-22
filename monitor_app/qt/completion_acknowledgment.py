"""Confirm a session completion whose line stayed on screen for three seconds while its AI app was in front."""
from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer

from monitor_app.session_tree import SessionRow

GRACE_MS = 3000  # how long a completion must stay on screen while its AI app is in front
CHECK_MS = 250  # while counting down, how often to look at the app in front and the lines on screen
RETRY_MS = 1000  # how soon to save again when the confirmation was not saved


class CompletionAcknowledgment(QObject):
    """Count down for the completions on screen of the AI app in front; the window reports both.

    A completion counts down only while its line can be seen and its AI app stays in front. Both are checked
    every CHECK_MS while counting down. A line found off screen, for one by a scroll or another page, starts
    its three seconds again when it is seen next. So does every countdown when another app is found in front,
    or one that could not be named. While the app in front is not known, each refresh looks it up again and
    no completion is taken as seen.
    """

    def __init__(self, parent: QObject, started_at: float,
                 acknowledge: dict[str, Callable[[SessionRow], bool]],
                 in_view: Callable[[str], tuple[SessionRow, ...]]) -> None:
        super().__init__(parent)
        self._started_at = started_at
        self._acknowledge = acknowledge  # per service: True once the completion is saved as seen
        self._in_view = in_view  # per service: the rows whose line can be seen now
        self._focused: str | None = None
        self._current_service: Callable[[], str | None] | None = None
        self._lookup_failing = False
        self._seen: dict[str, set[tuple[str, float]]] = {}
        self._pending: dict[tuple[str, float], tuple[SessionRow, float]] = {}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._check)

    def watch(self, current_service: Callable[[], str | None]) -> None:
        """Start counting down; current_service names the AI app in front, or None for another or unknown app."""
        self._current_service = current_service
        self.focus_changed(self._look_up())

    def focus_changed(self, provider: str | None) -> bool:
        """Take the app now in front. True when it differs from the one before."""
        if provider == self._focused:
            return False
        self._timer.stop()
        self._pending.clear()
        self._focused = provider
        return True

    def observe(self, provider: str) -> None:
        """Look at the rows of one service that can be seen on screen now."""
        if self._current_service is None:
            return
        finished = self._finished_in_view(provider)
        seen = self._seen.get(provider, set())
        if self._focused is None and finished.keys() - seen:
            # Another app, or one not known yet: ask again before taking the new completions as seen.
            self.focus_changed(self._look_up())
            if self._focused is None:
                return
        self._seen[provider] = set(finished)
        if provider != self._focused:
            return
        self._pending = {key: pending for key, pending in self._pending.items() if key in finished}
        due = time.monotonic() + GRACE_MS / 1000
        for key in finished.keys() - seen:
            self._pending[key] = (finished[key], due)
        self._schedule_next()

    def stop(self) -> None:
        self.focus_changed(None)
        self._current_service = None

    def _finished_in_view(self, provider: str) -> dict[tuple[str, float], SessionRow]:
        finished_states = ("done", "error") if provider == "antigravity" else ("done",)
        return {(row.session_id, row.updated_at): row for row in self._in_view(provider)
                if row.state in finished_states and row.session_id and row.updated_at > self._started_at}

    def _look_up(self) -> str | None:
        """The AI app in front, or None for another app or one that could not be looked up."""
        if self._current_service is None:
            return None
        try:
            provider = self._current_service()
        except Exception:
            if not self._lookup_failing:  # once for a run of failures
                logging.exception("FOREGROUND_LOOKUP_FAILED")
            self._lookup_failing = True
            return None
        self._lookup_failing = False
        return provider

    def _schedule_next(self) -> None:
        if self._pending:
            due = min(due for _, due in self._pending.values())
            wait = max(0, math.ceil((due - time.monotonic()) * 1000))
            self._timer.start(min(wait, CHECK_MS))
        else:
            self._timer.stop()

    def _check(self) -> None:
        provider = self._focused
        if provider is None or self._current_service is None:
            return
        if self._look_up() != provider:
            # Another app, or one that could not be named: the user may have left, so start again when seen.
            self._pending.clear()
            self._seen[provider] = set()
            return
        now = time.monotonic()
        in_view = self._finished_in_view(provider)
        retry_at = now + RETRY_MS / 1000
        for key, (row, due) in list(self._pending.items()):
            if key not in in_view:  # left the screen
                del self._pending[key]
                self._seen[provider].discard(key)
            elif due > now:
                continue
            elif self._acknowledge[provider](row):
                del self._pending[key]
            else:
                self._pending[key] = (row, retry_at)
        self._schedule_next()
