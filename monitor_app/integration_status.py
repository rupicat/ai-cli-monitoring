"""Publish a local session and usage snapshot for external integrations."""
from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Protocol

from monitor_app.antigravity_usage import AntigravityQuota
from monitor_app.app_storage import data_directory
from monitor_app.claude_usage import ClaudeUsage
from monitor_app.monitor_i18n import normalize_language
from monitor_app.monitor_preferences import Preferences
from monitor_app.monitor_usage import Quota
from monitor_app.quota_alerts import QuotaReading
from monitor_app.session_display import attention_rows
from monitor_app.session_tree import SessionRow
from monitor_app.status_store import save_status_data
from monitor_app.usage_display import claude_quotas

STATUS_VERSION = 1
SERVICES = ("claude", "codex", "antigravity")
USAGE_WINDOWS = {300: "5h", 10080: "7d"}


def integration_status_path() -> Path:
    return data_directory() / "integrations" / "status-v1.json"


class SessionStatus(Protocol):
    @property
    def items(self) -> tuple[SessionRow, ...]: ...

    @property
    def unread_done_count(self) -> int: ...


def _service_counts(status: SessionStatus) -> dict[str, int]:
    rows = status.items
    waiting = {row.session_id for row in attention_rows(rows) if row.session_id}
    working = {row.session_id for row in rows if row.state == "working" and row.session_id}
    return {
        "working": len(working - waiting),
        "waiting": len(waiting),
        "unreadDone": status.unread_done_count,
    }


def _window_percentages(readings: Iterable[tuple[int | None, int]]) -> dict[str, int | None]:
    percentages: dict[str, int | None] = dict.fromkeys(USAGE_WINDOWS.values())
    for minutes, remaining in readings:
        window = USAGE_WINDOWS.get(minutes) if minutes is not None else None
        if window is not None:
            previous = percentages[window]
            percentages[window] = remaining if previous is None else min(previous, remaining)
    return percentages


class IntegrationStatusPublisher:
    """Write changes from the monitor's refresh and clear its values when it goes offline."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._pid = os.getpid()
        self._usage = {service: _window_percentages(()) for service in SERVICES}
        self._usage_resets = {service: dict.fromkeys(USAGE_WINDOWS.values(), 0) for service in SERVICES}
        self._last_online: dict | None = None
        self._closed = False
        self._refresh_failed = False

    def set_usage(self, claude: ClaudeUsage, codex: Sequence[Quota],
                  antigravity: Sequence[AntigravityQuota],
                  confirmed_resets: Iterable[tuple[str, QuotaReading]] = ()) -> None:
        """Keep percentages from the same readings the monitor already draws."""
        self._usage = {
            "claude": _window_percentages((quota.duration_minutes, quota.remaining) for quota in claude_quotas(claude)),
            "codex": _window_percentages((quota.duration_minutes, quota.remaining) for quota in codex),
            "antigravity": _window_percentages(
                (quota.duration_minutes, quota.remaining_percent) for quota in antigravity if quota.group == "gemini"
            ),
        }
        reset_windows = {
            (service, USAGE_WINDOWS[reading.duration_minutes])
            for service, reading in confirmed_resets
            if reading.duration_minutes in USAGE_WINDOWS
            and (service != "antigravity" or reading.group == "gemini")
        }
        if reset_windows:
            self._usage_resets = {
                service: {window: count + ((service, window) in reset_windows) for window, count in windows.items()}
                for service, windows in self._usage_resets.items()
            }

    def refresh(self, preferences: Preferences, claude: SessionStatus, codex: SessionStatus,
                antigravity: SessionStatus) -> None:
        """Apply the saved opt-in to the latest session and quota data."""
        if self._closed:
            return
        try:
            if preferences.stream_deck_status:
                self.publish(preferences.language, claude=claude, codex=codex, antigravity=antigravity)
            else:
                self.go_offline()
        except Exception:
            if not self._refresh_failed:
                logging.exception("INTEGRATION_STATUS_REFRESH_FAILED")
            self._refresh_failed = True
        else:
            self._refresh_failed = False

    def close(self) -> None:
        """Mark the monitor offline and ignore refreshes scheduled during shutdown."""
        self._closed = True
        try:
            self.go_offline()
        except OSError:
            logging.exception("INTEGRATION_STATUS_OFFLINE_FAILED")

    def publish(self, language: str, *, claude: SessionStatus, codex: SessionStatus,
                antigravity: SessionStatus) -> None:
        snapshot = {
            "version": STATUS_VERSION,
            "pid": self._pid,
            "online": True,
            "language": normalize_language(language),
            "usage": self._usage,
            "usageResets": self._usage_resets,
            "services": {
                "claude": _service_counts(claude),
                "codex": _service_counts(codex),
                "antigravity": _service_counts(antigravity),
            },
        }
        if snapshot != self._last_online:
            if self._path is None:
                self._path = integration_status_path()
            save_status_data(snapshot, self._path)
            self._last_online = snapshot

    def go_offline(self) -> None:
        """Write offline only while this monitor still owns the snapshot."""
        if self._last_online is None or self._path is None:
            return
        try:
            current = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            current = None
        if current == self._last_online:
            offline = {
                **self._last_online,
                "online": False,
                "usage": {service: _window_percentages(()) for service in SERVICES},
                "services": {service: {"working": 0, "waiting": 0, "unreadDone": 0} for service in SERVICES},
            }
            save_status_data(offline, self._path)
        self._last_online = None
