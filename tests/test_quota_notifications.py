"""Check that quota alerts use reported values, localized labels and independent options."""
from dataclasses import replace
import unittest
from unittest.mock import Mock

from monitor_app.antigravity_usage import AntigravityQuota
from monitor_app.claude_usage import ClaudeUsage, ClaudeWindow
from monitor_app.monitor_preferences import Preferences
from monitor_app.monitor_quota_notifications import QuotaNotifications
from monitor_app.monitor_usage import Quota
from monitor_app.quota_alerts import QuotaReading


class QuotaNotificationTests(unittest.TestCase):
    def setUp(self):
        self.show, self.sound = Mock(), Mock()
        self.notifications = QuotaNotifications(self.show, self.sound)
        self.prefs = Preferences(language="en", notify_sound=False,
                                 sound_files={"antigravity_low": "sound.wav"})

    def update(self, at, *, claude=None, codex=None, ag=None):
        return self.notifications.update(
            self.prefs, claude=claude or ClaudeUsage(), codex=codex or [], codex_at=at,
            antigravity=ag or [], antigravity_at=at,
        )

    def test_low_option_groups_affected_providers_and_ignores_unchanged_observation(self):
        self.prefs = replace(self.prefs, notify_quota_low=True)
        self.update(100, codex=[Quota("", 35, 500, 300)],
                    ag=[AntigravityQuota("gemini", 10080, 33, 800)])
        self.show.assert_not_called()
        self.update(110, codex=[Quota("", 20, 500, 300)],
                    ag=[AntigravityQuota("gemini", 10080, 19, 800)])
        title, message = self.show.call_args.args
        self.assertEqual(title, "AI usage limits")
        self.assertIn("GPT · 5-hour limit: 20% left", message)
        self.assertIn("Antigravity · Gemini · 1-week limit: 19% left", message)
        self.assertEqual([c.args for c in self.sound.call_args_list],
                         [("codex_low", ""), ("antigravity_low", "sound.wav")])
        self.update(110, codex=[Quota("", 20, 500, 300)])
        self.show.assert_called_once()

    def test_mixed_quota_events_choose_both_sounds_and_deduplicate_reset(self):
        self.prefs = replace(self.prefs, notify_quota_low=True, notify_quota_reset=True,
                             sound_files={"codex_reset": "reset.wav", "codex_low": "low.wav"})
        self.update(100, codex=[Quota("", 35, 200, 300), Quota("", 70, 200, 10080),
                                Quota("", 60, 800, 60)])
        self.update(250, codex=[Quota("", 100, 500, 300), Quota("", 100, 500, 10080),
                                Quota("", 20, 800, 60)])
        self.assertEqual([entry.args for entry in self.sound.call_args_list],
                         [("codex_reset", "reset.wav"), ("codex_low", "low.wav")])
        self.show.assert_called_once()

    def test_custom_warning_threshold_is_shared_by_all_providers(self):
        self.prefs = replace(self.prefs, notify_quota_low=True, quota_warning_percent=10)
        for at, remaining in ((100, 25), (110, 20), (120, 10), (130, 9)):
            self.update(at, claude=ClaudeUsage(ClaudeWindow(100 - remaining, 500), saved_at=at),
                        codex=[Quota("", remaining, 500, 300)],
                        ag=[AntigravityQuota("gemini", 300, remaining, 500)])
            if remaining > 10:
                self.sound.assert_not_called()
        self.assertEqual([entry.args[0] for entry in self.sound.call_args_list],
                         ["claude_low", "codex_low", "antigravity_low"])
        self.show.assert_called_once()

    def test_confirmed_resets_are_available_when_popup_and_sound_are_off(self):
        self.assertFalse(self.prefs.notify_quota_reset)
        self.update(100, codex=[Quota("", 100, 200, 300)])
        self.assertEqual(self.update(150, codex=[Quota("", 19, 200, 300)]), [])
        self.assertEqual(self.update(250, codex=[Quota("", 100, 500, 300)]),
                         [("codex", QuotaReading("", 300, 100, 500))])
        self.assertEqual(self.update(250, codex=[Quota("", 100, 500, 300)]), [])
        self.show.assert_not_called()
        self.sound.assert_not_called()

    def test_full_to_full_resets_are_silent_for_all_providers(self):
        self.prefs = replace(self.prefs, notify_quota_reset=True)
        self.update(100, claude=ClaudeUsage(ClaudeWindow(0, 200), saved_at=100),
                    codex=[Quota("", 100, 200, 300)],
                    ag=[AntigravityQuota("gemini", 10080, 100, 200)])
        resets = self.update(250, claude=ClaudeUsage(ClaudeWindow(0, 500), saved_at=250),
                             codex=[Quota("", 100, 500, 300)],
                             ag=[AntigravityQuota("gemini", 10080, 100, 500)])
        self.assertEqual(resets, [
            ("claude", QuotaReading("", 300, 100, 500)),
            ("codex", QuotaReading("", 300, 100, 500)),
            ("antigravity", QuotaReading("gemini", 10080, 100, 500)),
        ])
        self.show.assert_not_called()
        self.sound.assert_not_called()

    def test_full_reset_does_not_mute_a_recovered_window_of_the_same_provider(self):
        self.prefs = replace(self.prefs, notify_quota_reset=True)
        self.update(100, codex=[Quota("", 100, 200, 300), Quota("", 83, 200, 10080)])
        resets = self.update(250, codex=[Quota("", 100, 500, 300), Quota("", 100, 500, 10080)])
        self.assertEqual([reading.duration_minutes for _, reading in resets], [300, 10080])
        title, message = self.show.call_args.args
        self.assertEqual(title, "AI usage limits")
        self.assertIn("GPT · 1-week limit: reset · 100% left", message)
        self.assertNotIn("5-hour", message)
        self.sound.assert_called_once_with("codex_reset", "")

    def test_reset_requires_fresh_recovery_and_does_not_enable_low_alert(self):
        self.prefs = replace(self.prefs, notify_quota_reset=True)
        self.update(100, claude=ClaudeUsage(ClaudeWindow(50, 200), saved_at=100))
        self.update(125, claude=ClaudeUsage(ClaudeWindow(90, 200), saved_at=125))
        self.update(250, claude=ClaudeUsage(ClaudeWindow(90, 200), saved_at=125))
        self.update(255, claude=ClaudeUsage(ClaudeWindow(90, 200), saved_at=255))
        self.show.assert_not_called()
        self.update(260, claude=ClaudeUsage(ClaudeWindow(2, 500), saved_at=260))
        self.show.assert_called_once_with("AI usage limits", "Claude · 5-hour limit: reset · 98% left")
        self.sound.assert_called_once_with("claude_reset", "")
