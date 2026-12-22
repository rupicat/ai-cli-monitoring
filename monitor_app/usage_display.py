"""Decide what the usage cards say: quotas, stale notices, refresh age, status text and bar color."""
from __future__ import annotations

import time
from datetime import datetime

from monitor_app.claude_usage import ClaudeUsage, format_age, remaining_percent
from monitor_app.monitor_i18n import Message, error_text, text
from monitor_app.monitor_usage import ClaudeQuota, Quota, quota_label
from monitor_app.quota_alerts import DEFAULT_QUOTA_WARNING_PERCENT

LOW_QUOTA_COLOR = "#d53670"
CLAUDE_STALE_SECONDS = 30 * 60


def claude_quotas(usage: ClaudeUsage) -> list[Quota]:
    now = time.time()
    result = []
    for minutes, window in ((300, usage.five_hour), (10080, usage.seven_day)):
        if window is not None:
            result.append(ClaudeQuota(quota_label(minutes, ""), remaining_percent(window, now),
                                      int(window.resets_at) or None, minutes))
    return result


def claude_usage_is_stale(usage: ClaudeUsage, quotas: list[Quota]) -> bool:
    return not quotas or time.time() - usage.saved_at > CLAUDE_STALE_SECONDS


def stale_message(usage: ClaudeUsage, language: str) -> str:
    heading = text(language, "usage.claude_stale")
    if not usage.saved_at:
        return "\n".join((heading, text(language, "usage.claude_no_saved"), text(language, "usage.claude_wait_for_chat")))
    saved = datetime.fromtimestamp(usage.saved_at).strftime("%H:%M")
    return "\n".join((
        heading,
        text(language, "usage.claude_last_update", age=format_age(usage.saved_at, language=language), time=saved),
        text(language, "usage.claude_auto_update"),
        text(language, "usage.claude_manual_update"),
    ))


def last_refresh_message(usage: ClaudeUsage, gpt_updated_at: float, language: str,
                         *, antigravity_updated_at: float = 0.0) -> str:
    claude_updated_at = usage.saved_at if usage.five_hour or usage.seven_day else 0.0
    updated_at = max(claude_updated_at, gpt_updated_at, antigravity_updated_at)
    if not updated_at:
        return text(language, "usage.not_refreshed")
    return text(language, "usage.last_refresh", age=format_age(updated_at, language=language, show_seconds=True))


def short_quota_label(minutes: int | None, language: str) -> str:
    if not minutes:
        return ""
    for divisor, unit in ((10080, "week"), (1440, "day"), (60, "hour"), (1, "minute")):
        if minutes % divisor == 0:
            return text(language, f"usage.short_{unit}", count=minutes // divisor)
    return ""


def quota_color(remaining: int, accent: str, warning_percent: int = DEFAULT_QUOTA_WARNING_PERCENT) -> str:
    return accent if remaining > warning_percent else LOW_QUOTA_COLOR


def gpt_status_text(language: str, *, last_error: Message | str, has_usage: bool, demo: bool, loading: bool) -> str | None:
    """Text above the Codex quota cards, or None when the cards speak for themselves."""
    if last_error:
        previous = text(language, "usage.previous") if has_usage else ""
        return "\n".join(part for part in (
            text(language, "usage.failed"), previous, error_text(language, last_error), text(language, "usage.retry"),
        ) if part)
    if demo and has_usage:
        return text(language, "usage.demo")
    if not has_usage or loading:
        return text(language, "usage.loading")
    return None
