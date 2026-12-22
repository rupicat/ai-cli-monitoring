"""Verify that the monitor publishes only its current, aggregate integration status."""
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from monitor_app import integration_status
from monitor_app.antigravity_hook import AntigravityStatus
from monitor_app.antigravity_usage import AntigravityQuota
from monitor_app.claude_status import ClaudeStatus
from monitor_app.claude_usage import ClaudeUsage, ClaudeWindow
from monitor_app.codex_status import CodexStatus, summarize_codex_status
from monitor_app.monitor_preferences import normalize_preferences
from monitor_app.monitor_usage import Quota
from monitor_app.quota_alerts import QuotaReading
from monitor_app.session_tree import SessionRow


class IntegrationStatusTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.data_dir = Path(folder.name)
        patcher = patch.object(integration_status, "data_directory", return_value=self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = self.data_dir / "integrations" / "status-v1.json"
        self.publisher = integration_status.IntegrationStatusPublisher()

    def read(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def publish(self, language="ko", *, claude=ClaudeStatus(), codex=CodexStatus(),
                antigravity=AntigravityStatus()):
        self.publisher.publish(language, claude=claude, codex=codex, antigravity=antigravity)

    def test_publish_aggregates_and_uses_actionable_codex_waiting(self):
        claude = ClaudeStatus(items=(
            SessionRow("folder", title="private path"),
            SessionRow("working", session_id="private ID", prompt="private prompt"),
            SessionRow("working", session_id="private ID"),
            SessionRow("waiting", session_id="claude-user-input"),
            SessionRow("done", session_id="claude-finished"),
            SessionRow("idle", session_id="claude-read"),
        ), unread_done_count=1)
        codex = summarize_codex_status({"sessions": {
            "automatic": {"name": "Automatic", "state": "waiting", "updated_at": 100,
                          "pending_requests": [["1", "approval"]]},
            "input": {"name": "Input", "state": "waiting", "updated_at": 100,
                      "pending_requests": [["2", "request_user_input"]]},
            "approval": {"name": "Approval", "state": "working", "updated_at": 100},
        }}, now=100, approval_titles=frozenset({"Approval"}))
        antigravity = AntigravityStatus(items=(SessionRow("error", session_id="ag-finished"),), unread_done_count=1)

        self.publish(claude=claude, codex=codex, antigravity=antigravity)

        self.assertEqual(self.read(), {
            "version": 1, "pid": os.getpid(), "online": True, "language": "ko",
            "usage": {
                "claude": {"5h": None, "7d": None},
                "codex": {"5h": None, "7d": None},
                "antigravity": {"5h": None, "7d": None},
            },
            "usageResets": dict.fromkeys(integration_status.SERVICES, {"5h": 0, "7d": 0}),
            "services": {
                "claude": {"working": 1, "waiting": 1, "unreadDone": 1},
                "codex": {"working": 1, "waiting": 2, "unreadDone": 0},
                "antigravity": {"working": 0, "waiting": 0, "unreadDone": 1},
            },
        })
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_publishes_exact_windows_for_each_service_and_only_gemini_for_antigravity(self):
        claude = ClaudeUsage(five_hour=ClaudeWindow(80, 0))
        codex = [Quota("5h", 0, None, 300), Quota("7d", 90, None, 10080),
                 Quota("Duplicate 7d", 85, None, 10080), Quota("Other", 1, None, 60)]
        antigravity = [AntigravityQuota("gemini", 300, 72, None),
                       AntigravityQuota("claude_gpt", 10080, 1, None)]
        with patch.object(integration_status, "save_status_data", wraps=integration_status.save_status_data) as write:
            self.publisher.set_usage(claude, codex, antigravity)
            self.publish()
            self.assertEqual(self.read()["usage"], {
                "claude": {"5h": 20, "7d": None},
                "codex": {"5h": 0, "7d": 85},
                "antigravity": {"5h": 72, "7d": None},
            })
            self.publisher.set_usage(claude, codex, list(reversed(antigravity)))
            self.publish()
            self.assertEqual(write.call_count, 1)
            self.publisher.set_usage(claude, codex, [AntigravityQuota("gemini", 10080, 42, None)])
            self.publish()
            self.assertEqual(self.read()["usage"]["antigravity"], {"5h": None, "7d": 42})
            self.assertEqual(write.call_count, 2)
            self.publisher.go_offline()
            self.assertEqual(self.read()["usage"]["antigravity"], {"5h": None, "7d": None})

    def test_confirmed_resets_write_once_even_when_percentages_stay_the_same(self):
        self.publisher.set_usage(ClaudeUsage(), [Quota("5h", 100, 500, 300)],
                                 [AntigravityQuota("gemini", 10080, 100, 500)])
        self.publish()
        with patch.object(integration_status, "save_status_data", wraps=integration_status.save_status_data) as write:
            codex = [Quota("5h", 100, 800, 300)]
            antigravity = [AntigravityQuota("gemini", 10080, 100, 800)]
            self.publisher.set_usage(ClaudeUsage(), codex, antigravity, [
                ("codex", QuotaReading("primary", 300, 100, 800)),
                ("codex", QuotaReading("secondary", 300, 100, 800)),
                ("antigravity", QuotaReading("gemini", 10080, 100, 800)),
                ("antigravity", QuotaReading("claude_gpt", 300, 100, 800)),
                ("claude", QuotaReading("", 60, 100, 800)),
            ])
            self.publish()
            self.assertEqual(self.read()["usageResets"], {
                "claude": {"5h": 0, "7d": 0},
                "codex": {"5h": 1, "7d": 0},
                "antigravity": {"5h": 0, "7d": 1},
            })
            self.publisher.set_usage(ClaudeUsage(), codex, antigravity)
            self.publish()
            self.assertEqual(write.call_count, 1)

    def test_only_material_changes_write(self):
        original = SessionRow("working", title="first", session_id="claude")
        with patch.object(integration_status, "save_status_data", wraps=integration_status.save_status_data) as write:
            self.publish(claude=ClaudeStatus(items=(original,)))
            self.publish(claude=ClaudeStatus(items=(replace(original, title="new"),)))
            self.assertEqual(write.call_count, 1)
            self.publish("en", claude=ClaudeStatus(items=(original,)))
            self.assertEqual(write.call_count, 2)
            self.publish("en", claude=ClaudeStatus(items=(replace(original, state="waiting"),)))
            self.assertEqual(write.call_count, 3)
        self.assertEqual(self.read()["language"], "en")
        self.assertEqual(self.read()["services"]["claude"]["waiting"], 1)

    def test_offline_only_after_publish_and_only_once(self):
        self.publisher.go_offline()
        self.assertFalse(self.path.parent.exists())
        self.publish(claude=ClaudeStatus(items=(SessionRow("working", session_id="claude"),)))
        with patch.object(integration_status, "save_status_data", wraps=integration_status.save_status_data) as write:
            self.publisher.go_offline()
            self.publisher.go_offline()
            self.assertEqual(write.call_count, 1)
        snapshot = self.read()
        self.assertFalse(snapshot["online"])
        self.assertEqual(snapshot["pid"], os.getpid())
        self.assertEqual(snapshot["services"]["claude"], {"working": 0, "waiting": 0, "unreadDone": 0})
        self.publish()
        self.assertTrue(self.read()["online"])

    def test_offline_preserves_a_replaced_snapshot(self):
        self.publish()
        newer = {**self.read(), "pid": os.getpid() + 1}
        self.path.write_text(json.dumps(newer), encoding="utf-8")
        self.publisher.go_offline()
        self.assertEqual(self.read(), newer)

    def test_failed_replace_can_retry_without_recording_the_failed_snapshot(self):
        with patch.object(integration_status, "save_status_data", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.publish()
        self.assertFalse(self.path.exists())
        self.publish()
        self.assertTrue(self.read()["online"])

    def test_snapshot_sharing_is_opt_in(self):
        self.assertFalse(normalize_preferences({}).stream_deck_status)
        self.assertFalse(normalize_preferences({"stream_deck_status": "true"}).stream_deck_status)
        self.assertTrue(normalize_preferences({"stream_deck_status": True}).stream_deck_status)
