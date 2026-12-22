"""Detect resets and first low readings in successive quota snapshots."""
from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

DEFAULT_QUOTA_WARNING_PERCENT = 20
MAX_QUOTA_WARNING_PERCENT = 99
_RESET_FALLBACK_MAX_PERCENT = 20


@dataclass(frozen=True)
class QuotaReading:
    group: str
    duration_minutes: int | None
    remaining: int
    reset_at: float | None


@dataclass(frozen=True)
class QuotaAlert:
    kind: Literal["low", "reset"]
    reading: QuotaReading
    previous_remaining: int


@dataclass(frozen=True)
class _QuotaState:
    remaining: int
    reset_at: float | None
    low_reported: bool = False

    def confirms_reset(self, reading: QuotaReading, measured_at: float) -> bool:
        if self.reset_at is None or measured_at < self.reset_at:
            return False
        if reading.reset_at is not None:
            return reading.reset_at > self.reset_at
        # Some providers omit the timer when the allowance returns to full.
        return self.remaining <= _RESET_FALLBACK_MAX_PERCENT and reading.remaining == 100


class QuotaAlertTracker:
    """Keep independent baselines for each provider's quota groups and windows."""

    def __init__(self) -> None:
        self._last_measured_at: dict[str, float] = {}
        self._states: dict[tuple[str, str, int | None], _QuotaState] = {}

    def observe(self, provider: str, measured_at: float,
                readings: Iterable[QuotaReading], *, warning_percent: int = DEFAULT_QUOTA_WARNING_PERCENT) -> tuple[QuotaAlert, ...]:
        """Accept a successful snapshot, with missing windows left in their last known state."""
        if not math.isfinite(measured_at) or measured_at <= self._last_measured_at.get(provider, -math.inf):
            return ()

        alerts: list[QuotaAlert] = []
        seen: set[tuple[str, str, int | None]] = set()
        for reading in readings:
            key = (provider, reading.group, reading.duration_minutes)
            if key in seen:
                continue
            seen.add(key)
            if reading.reset_at is not None and (
                not math.isfinite(reading.reset_at) or reading.reset_at <= measured_at
            ):
                continue  # An invalid or elapsed deadline cannot establish a current reading.

            previous = self._states.get(key)
            if previous is None or previous.confirms_reset(reading, measured_at):
                self._states[key] = _QuotaState(reading.remaining, reading.reset_at)
                if previous is not None:
                    alerts.append(QuotaAlert("reset", reading, previous.remaining))
                continue

            low_reported = previous.low_reported
            if not low_reported and previous.remaining > warning_percent >= reading.remaining:
                alerts.append(QuotaAlert("low", reading, previous.remaining))
                low_reported = True
            reset_at = previous.reset_at if reading.reset_at is None else reading.reset_at
            self._states[key] = _QuotaState(reading.remaining, reset_at, low_reported)

        if seen:
            self._last_measured_at[provider] = measured_at
        return tuple(alerts)
