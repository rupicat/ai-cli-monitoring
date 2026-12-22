"""Verify that disk discoveries preserve hook updates, acknowledgments and watcher lifetimes."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from monitor_app import session_discovery as discovery
from monitor_app.claude_status import record_hook_event
from monitor_app.status_store import load_status_strict, save_status_data
from tests.qt_support import QtTestCase
from monitor_app.qt import session_record_watcher as watch


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "status.json"
        self.now = time.time()
        self.done = dict(state="done", unread_done=True, updated_at=self.now, prompt_id="first")

    def test_same_turn_cannot_reopen_but_new_turn_can_complete(self):
        with patch.object(discovery.claude_session_recovery, "discover") as reader:
            reader.return_value = {"a": self.done}
            self.assertEqual(discovery.recover("claude", self.path, self.root, 0), 1)
            data = load_status_strict(self.path)
            self.assertEqual(data["last_completed_at"], self.now)
            data["sessions"]["a"]["unread_done"] = False
            save_status_data(data, self.path)
            reader.return_value = {"a": dict(self.done, updated_at=self.now + 1)}
            self.assertEqual(discovery.recover("claude", self.path, self.root, 0), 0)
            reader.return_value["a"]["prompt_id"] = "second"
            self.assertEqual(discovery.recover("claude", self.path, self.root, 0), 1)

    def test_hook_wins_race_and_other_sessions_survive(self):
        def while_scanning(*args, **kwargs):
            save_status_data({"sessions": {"a": {"state": "waiting", "updated_at": self.now},
                                           "b": {"updated_at": self.now}, "expired": {"updated_at": self.now - 90000}}}, self.path)
            return {"a": self.done, "c": self.done}

        with patch.object(discovery.antigravity_session_recovery, "discover", side_effect=while_scanning):
            self.assertEqual(discovery.recover("antigravity", self.path, self.root, 0), 1)
        rows = load_status_strict(self.path)["sessions"]
        self.assertEqual(set(rows), {"a", "b", "c"})
        self.assertEqual(rows["a"]["state"], "waiting")

    def test_only_confirmed_interrupt_clears_pending_approval(self):
        waiting = dict(state="waiting", updated_at=self.now - 1, turn_id="same")
        save_status_data({"sessions": {"a": waiting}}, self.path)
        event = dict(state="idle", updated_at=self.now, turn_id="same")
        with patch.object(discovery.codex_session_recovery, "discover", return_value={"a": event}):
            self.assertEqual(discovery.recover("codex", self.path, self.root, 0), 0)
            event["interrupted"] = True
            self.assertEqual(discovery.recover("codex", self.path, self.root, 0), 1)

    def test_explicit_claude_end_is_not_rediscovered(self):
        save_status_data({"sessions": {"a": self.done}}, self.path)
        record_hook_event({"hook_event_name": "SessionEnd", "session_id": "a"},
                          path=self.path, now=self.now + 1)
        with patch.object(discovery.claude_session_recovery, "discover", return_value={"a": self.done}):
            self.assertEqual(discovery.recover("claude", self.path, self.root, 0), 0)
        self.assertNotIn("a", load_status_strict(self.path)["sessions"])


class RecordWatcherTests(QtTestCase):
    def test_idle_audit_burst_replacement_wal_and_shutdown(self):
        home = self.settings.parent
        db = home / ".gemini/antigravity-cli/conversation_summaries.db"
        db.parent.mkdir(parents=True)
        db.touch()
        wal = db.with_name(db.name + "-wal")
        pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(pool.shutdown)
        reader = self.replace(watch, "recover", unittest.mock.Mock(return_value=0))
        watcher = watch.SessionRecordWatcher(self.app, pool, {"antigravity": home / "status.json"}, home)
        self.addCleanup(watcher.close)
        self.wait_for(lambda: bool(watcher.watcher.files()), "watch registration")
        watcher._audit()
        self.wait_for(lambda: not watcher.pending, "idle check")
        self.assertEqual(reader.call_count, 1)
        for i in range(10):
            db.write_bytes(bytes(i + 1))
        self.wait_for(lambda: reader.call_count == 2 and not watcher.pending, "one batch")
        replacement = db.with_suffix(".new")
        replacement.write_bytes(b"replacement")
        replacement.replace(db)
        self.wait_for(lambda: reader.call_count == 3 and not watcher.pending, "replacement")
        wal.write_bytes(b"wal")
        self.wait_for(lambda: reader.call_count == 4 and not watcher.pending, "WAL creation")
        watcher.close()
        self.assertFalse(watcher.watcher.files() or watcher.watcher.directories())

    def test_contention_retries_without_new_signal_and_releases_watches(self):
        home = self.settings.parent
        db = home / ".codex/state_5.sqlite"
        db.parent.mkdir()
        db.touch()
        pool = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(pool.shutdown)
        reader = self.replace(watch, "recover", unittest.mock.Mock(side_effect=[OSError("busy"), 0]))
        with self.assertLogs(level="WARNING"):
            watcher = watch.SessionRecordWatcher(self.app, pool, {"codex": home / "status.json"}, home)
            self.addCleanup(watcher.close)
            self.wait_for(lambda: reader.call_count == 2 and not watcher.pending, "retry after contention")
        self.assertTrue(watcher.watcher.files())
