"""Coordinate the monitor’s usage refreshes."""
from __future__ import annotations

import logging
import math
import threading
import time
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from monitor_app.antigravity_usage import AntigravityQuota, fetch_antigravity_usage
from monitor_app.codex_app_server import UsageError
from monitor_app.monitor_i18n import Message, text
from monitor_app.monitor_preferences import MAX_REFRESH_SECONDS, MIN_REFRESH_SECONDS

if TYPE_CHECKING:
    from monitor_app.claude_usage import ClaudeUsagePoller
    from monitor_app.codex_refresh import UsagePoller


@dataclass(frozen=True)
class Quota:
    label: str
    remaining: int
    resets_at: int | None
    duration_minutes: int | None
    fallback_key: str | None = None

    def label_for(self, language: str) -> str:
        fallback = text(language, self.fallback_key) if self.fallback_key else self.label
        return quota_label(self.duration_minutes, fallback, language=language)

    @property
    def reset_label(self) -> str:
        return self.reset_text("ko")

    def reset_text(self, language: str, *, compact: bool = False) -> str:
        if self.resets_at is None:
            return "—" if compact else text(language, "usage.no_reset")
        delta = self.resets_at - int(time.time())
        if delta <= 0:
            return text(language, "usage.reset_pending")
        if delta >= 86400:
            key = "usage.reset_days_short" if compact else "usage.reset_days"
            return text(language, key, days=delta // 86400, hours=delta % 86400 // 3600)
        if delta >= 3600:
            key = "usage.reset_hours_short" if compact else "usage.reset_hours"
            return text(language, key, hours=delta // 3600, minutes=delta % 3600 // 60)
        key = "usage.reset_minutes_short" if compact else "usage.reset_minutes"
        return text(language, key, minutes=max(1, (delta + 59) // 60))


@dataclass(frozen=True)
class ClaudeQuota(Quota):
    """Claude 창은 초기화 시각이 지나면 새 값이 올 때까지 '초기화됨'으로 보여줍니다."""

    def reset_text(self, language: str, *, compact: bool = False) -> str:
        if self.resets_at is not None and self.resets_at <= int(time.time()):
            return text(language, "usage.claude_reset_short" if compact else "usage.claude_reset")
        return super().reset_text(language, compact=compact)


def _bucket(data: dict[str, Any]) -> dict[str, Any]:
    by_id = data.get("rateLimitsByLimitId") or data.get("rate_limits_by_limit_id")
    if isinstance(by_id, dict) and by_id:
        choice = by_id.get("codex")
        if not isinstance(choice, dict):
            choice = next((x for x in by_id.values() if isinstance(x, dict)), None)
        if isinstance(choice, dict):
            return choice
    legacy = data.get("rateLimits") or data.get("rate_limits")
    if isinstance(legacy, dict):
        return legacy
    raise UsageError(Message("error.codex_usage_missing"))


def quota_label(minutes: int | None, fallback: str, *, language: str = "ko") -> str:
    if not minutes or minutes <= 0:
        return fallback
    if minutes % 10080 == 0:
        return text(language, "usage.quota_weeks", count=minutes // 10080)
    if minutes % 1440 == 0:
        return text(language, "usage.quota_days", count=minutes // 1440)
    if minutes % 60 == 0:
        return text(language, "usage.quota_hours", count=minutes // 60)
    return text(language, "usage.quota_minutes", count=minutes)


def parse_limits(data: dict[str, Any]) -> tuple[str, list[Quota], str | None]:
    """Keep the command-line JSON labels and credits text stable."""
    plan, quotas, credits = parse_quota_snapshot(data)
    return plan, quotas, str(credits) if credits is not None else None


def parse_quota_snapshot(data: dict[str, Any]) -> tuple[str, list[Quota], Message | None]:
    """Read quota values with messages the UI can localize."""
    bucket = _bucket(data)
    plan = str(bucket.get("planType") or "Codex").upper()
    quotas: list[Quota] = []
    for key, fallback_key in (("primary", "usage.primary"), ("secondary", "usage.secondary")):
        raw = bucket.get(key)
        if not isinstance(raw, dict):
            continue
        used = raw.get("usedPercent", raw.get("used_percent"))
        try:
            percent = float(used)
        except (TypeError, ValueError, OverflowError):
            continue
        if not math.isfinite(percent):
            continue
        remaining = max(0, min(100, round(100 - percent)))
        duration = raw.get("windowDurationMins", raw.get("window_duration_mins"))
        reset = raw.get("resetsAt", raw.get("resets_at"))
        try:
            duration_num = int(duration) if duration is not None else None
        except (ValueError, TypeError, OverflowError):
            duration_num = None
        try:
            reset_num = int(reset) if reset is not None else None
        except (ValueError, TypeError, OverflowError):
            reset_num = None
        label = quota_label(duration_num, text("ko", fallback_key))
        quotas.append(Quota(label, remaining, reset_num, duration_num, fallback_key))
    # 존재하는 한도만 표시하며, 5시간 한도가 제공되면 주간 한도보다 먼저 표시합니다.
    # 지원하지 않는 요금제에 대해 5시간 한도를 만들어내지 않습니다.
    quotas.sort(key=lambda quota: (quota.duration_minutes is None, quota.duration_minutes or 0))
    credits = bucket.get("credits")
    credit_message: Message | None = None
    if isinstance(credits, dict):
        balance = credits.get("balance")
        if credits.get("unlimited"):
            credit_message = Message("usage.unlimited_credits")
        elif balance not in (None, "", "0", "0.0"):
            credit_message = Message("usage.credits", balance=str(balance)[:20])
    if not quotas:
        raise UsageError(Message("error.codex_percent_missing"))
    return plan, quotas, credit_message


class AntigravityUsageRefresh:
    """Keep the last good reading and allow at most one CLI query in flight."""

    def __init__(self, pool: ThreadPoolExecutor, *, enabled: bool) -> None:
        self._pool = pool
        self._cancel = threading.Event()
        self._pending: Future[list[AntigravityQuota]] | None = None
        self.enabled = enabled
        self.quotas: list[AntigravityQuota] = []
        self.updated_at = 0.0
        self.failed = False

    @property
    def loading(self) -> bool:
        return self._pending is not None

    def refresh(self) -> None:
        if self.enabled and not self.loading and not self._cancel.is_set():
            self._pending = self._pool.submit(fetch_antigravity_usage, cancel=self._cancel)

    def poll(self) -> None:
        pending = self._pending
        if pending is None or not pending.done():
            return
        self._pending = None
        try:
            quotas = pending.result()
        except Exception as exc:
            logging.warning("ANTIGRAVITY_USAGE_REFRESH_ERROR %s", type(exc).__name__)
            quotas = []
        self.failed = not quotas
        if quotas:
            self.quotas, self.updated_at = quotas, time.time()

    def close(self, *, wait: bool = False) -> None:
        self._cancel.set()
        pending = self._pending
        if pending is None:
            return
        pending.cancel()
        if wait:
            try:
                pending.result()
            except CancelledError:
                pass
            except Exception as exc:
                logging.warning("ANTIGRAVITY_USAGE_REFRESH_ERROR %s", type(exc).__name__)


class UsageRefreshSchedule:
    """Dispatch usage queries from one UI clock without waiting for any provider."""

    def __init__(self, gpt: UsagePoller, claude: ClaudeUsagePoller | None, refresh_seconds: int,
                 *, antigravity: AntigravityUsageRefresh | None = None) -> None:
        self._gpt = gpt
        self._claude = claude
        self._antigravity = antigravity
        self.set_refresh_seconds(refresh_seconds)
        self._next_due = 0.0

    def set_refresh_seconds(self, seconds: int) -> None:
        self.refresh_seconds = max(MIN_REFRESH_SECONDS, min(MAX_REFRESH_SECONDS, int(seconds)))
        self._next_due = time.monotonic() + self.refresh_seconds

    def poll(self) -> None:
        now = time.monotonic()
        if now >= self._next_due:
            self._dispatch(now, manual=False)

    def refresh(self) -> None:
        self._dispatch(time.monotonic(), manual=True)

    def _dispatch(self, now: float, *, manual: bool) -> None:
        self._next_due = now + self.refresh_seconds
        if self._claude is not None:
            self._claude.refresh()
        self._gpt.refresh(manual=manual)
        if self._antigravity is not None:
            self._antigravity.refresh()
