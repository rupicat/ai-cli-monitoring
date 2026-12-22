"""Verify a quota alert follows a real transition, once per known usage window."""
import unittest

from monitor_app.quota_alerts import QuotaAlertTracker, QuotaReading


def sample(remaining, reset_at=200, *, group="gemini", minutes=300):
    return QuotaReading(group, minutes, remaining, reset_at)


class QuotaAlertTests(unittest.TestCase):
    def setUp(self):
        self.tracker = QuotaAlertTracker()

    def observe(self, at, *readings, provider="antigravity"):
        return tuple(alert.kind for alert in self.tracker.observe(provider, at, readings))

    def test_inclusive_crossing_once_until_a_confirmed_reset(self):
        self.assertEqual(self.observe(100, sample(25)), ())
        self.assertEqual(self.observe(110, sample(20)), ("low",))
        self.assertEqual(self.observe(120, sample(23)), ())
        self.assertEqual(self.observe(130, sample(18)), ())
        self.assertEqual(self.observe(200, sample(18)), ())
        self.assertEqual(self.observe(201, sample(100, 400)), ("reset",))
        self.assertEqual(self.observe(210, sample(16, 400)), ("low",))

    def test_initial_low_or_failed_read_does_not_alert(self):
        self.assertEqual(self.observe(100, sample(10)), ())
        self.assertEqual(self.observe(105), ())
        self.assertEqual(self.observe(110, sample(11)), ())

    def test_old_and_duplicate_observations_cannot_touch_baseline(self):
        self.assertEqual(self.observe(100, sample(25)), ())
        self.assertEqual(self.observe(90, sample(19)), ())
        self.assertEqual(self.observe(100, sample(19)), ())
        self.assertEqual(self.observe(110, sample(19)), ("low",))

    def test_windows_and_providers_are_independent_across_partial_updates(self):
        weekly = sample(28, 800, minutes=10080)
        self.assertEqual(self.observe(100, sample(30), weekly), ())
        self.assertEqual(self.observe(110, sample(20)), ("low",))
        self.assertEqual(self.observe(115, sample(19), provider="claude"), ())
        self.assertEqual(self.observe(120, sample(19, 800, minutes=10080)), ("low",))
        self.assertEqual(self.observe(130, sample(19, group="claude_gpt")), ())

    def test_missing_or_invalid_clock_does_not_create_a_reset(self):
        self.assertEqual(self.observe(100, sample(65, None)), ())
        self.assertEqual(self.observe(110, sample(35, float("nan"))), ())
        self.assertEqual(self.observe(120, sample(100, None)), ())
        self.assertEqual(self.observe(130, sample(20, None)), ("low",))

    def test_full_reading_after_known_deadline_can_confirm_reset_without_new_clock(self):
        self.assertEqual(self.observe(100, sample(11)), ())
        self.assertEqual(self.observe(199, sample(100, None)), ())
        self.assertEqual(self.observe(200, sample(5, 300)), ("reset",))
        self.assertEqual(self.observe(250, sample(4, 300)), ())
        self.assertEqual(self.observe(301, sample(100, None)), ("reset",))
        self.assertEqual(self.observe(310, sample(100, None)), ())
