"""Translate successful provider readings into opt-in usage limit notifications."""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable

from monitor_app.antigravity_usage import AntigravityQuota
from monitor_app.claude_usage import ClaudeUsage
from monitor_app.completion_sound import sound_key
from monitor_app.monitor_i18n import text
from monitor_app.monitor_preferences import Preferences
from monitor_app.monitor_usage import Quota, quota_label
from monitor_app.quota_alerts import QuotaAlert, QuotaAlertTracker, QuotaReading

_PROVIDERS = {"claude": "Claude", "codex": "GPT", "antigravity": "Antigravity"}
_AG_GROUPS = {"gemini", "claude_gpt"}


def _claude_readings(usage: ClaudeUsage) -> Iterable[QuotaReading]:
    for minutes, window in ((300, usage.five_hour), (10080, usage.seven_day)):
        if window is not None and math.isfinite(window.used):
            # The card can visually count down to full. Alerts use only reported utilization.
            remaining = max(0, min(100, round(100 - window.used)))
            yield QuotaReading("", minutes, remaining, window.resets_at or None)


def _alert_line(provider: str, alert: QuotaAlert, language: str) -> str:
    reading = alert.reading
    group = reading.group
    labels = [_PROVIDERS[provider]]
    if group in _AG_GROUPS:
        labels.append(text(language, f"usage.antigravity_{group}"))
    fallback = text(language, group) if group in ("usage.primary", "usage.secondary") else ""
    window = quota_label(reading.duration_minutes, fallback, language=language)
    if window:
        labels.append(window)
    return text(language, f"usage.alert_{alert.kind}", label=" · ".join(labels), remaining=reading.remaining)


class QuotaNotifications:
    """Evaluate each new observation once and send a combined notification for the current refresh."""

    def __init__(self, show_message: Callable[[str, str], None] | None,
                 play_sound: Callable[[str, str], None]) -> None:
        self._tracker = QuotaAlertTracker()
        self._show_message = show_message
        self._play_sound = play_sound

    def update(self, prefs: Preferences, *, claude: ClaudeUsage, codex: list[Quota], codex_at: float,
               antigravity: list[AntigravityQuota], antigravity_at: float) -> list[tuple[str, QuotaReading]]:
        batches = (
            ("claude", claude.saved_at, _claude_readings(claude)),
            ("codex", codex_at, (QuotaReading(q.fallback_key or "", q.duration_minutes,
                                              q.remaining, q.resets_at) for q in codex)),
            ("antigravity", antigravity_at, (QuotaReading(q.group, q.duration_minutes,
                                                          q.remaining_percent, q.reset_at) for q in antigravity)),
        )
        confirmed_resets = []
        messages = []
        sound_keys: dict[str, None] = {}
        for provider, measured_at, readings in batches:
            alerts = self._tracker.observe(provider, measured_at, readings, warning_percent=prefs.quota_warning_percent)
            for alert in alerts:
                if alert.kind == "reset":
                    confirmed_resets.append((provider, alert.reading))
                    if alert.previous_remaining == alert.reading.remaining == 100:
                        continue  # The desktop notification can also make a sound.
                enabled = prefs.notify_quota_reset if alert.kind == "reset" else prefs.notify_quota_low
                if enabled:
                    messages.append(_alert_line(provider, alert, prefs.language))
                    sound_keys[sound_key(provider, alert.kind)] = None
        if messages and self._show_message is not None:
            self._show_message(text(prefs.language, "usage.alert_title"), "\n".join(messages))
        for key in sound_keys:
            self._play_sound(key, prefs.sound_files.get(key, ""))
        return confirmed_resets
