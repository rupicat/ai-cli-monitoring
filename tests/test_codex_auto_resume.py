"""Verify which Codex quota pauses the monitor can resume."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from monitor_app.codex_auto_resume import CodexAutoResume
from monitor_app.codex_status import summarize_codex_status
from monitor_app.monitor_preferences import Preferences, normalize_preferences
from monitor_app.monitor_usage import Quota
from monitor_app.status_store import save_status_data

SID = "12345678-1234-4234-a234-123456789abc"
TURN = "stopped-turn"


class TestCodexAutoResume(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.pool = stack.enter_context(ThreadPoolExecutor(max_workers=2))
        self.status = self.root / "codex-status.json"
        self.home = self.root / ".codex"
        self.rollout = self.home / "sessions" / "rollout.jsonl"
        self.rollout.parent.mkdir(parents=True)
        self.now = int(time.time())
        self.since = self.now - 120
        self.stopped_at = self.now - 90
        self.deadline = self.now - 30
        self.entry = {"state": "idle", "idle_reason": "quota_exhausted", "turn_failed": True,
                      "turn_id": TURN, "updated_at": self.stopped_at, "started_at": self.stopped_at - 15}
        self.save_entry()
        self.append("session_meta", {"id": SID})
        self.append("event_msg", {"type": "task_started", "turn_id": TURN})
        self.append("event_msg", {"type": "task_complete", "turn_id": TURN,
                                 "error": {"codex_error_info": "usageLimitExceeded"}})
        with closing(sqlite3.connect(self.home / "state_99.sqlite")) as connection, connection:
            connection.executescript("""
                CREATE TABLE threads (id TEXT, rollout_path TEXT, archived INTEGER,
                                      attached_thread_parent_id TEXT, source TEXT, thread_source TEXT);
                CREATE TABLE thread_spawn_edges (child_thread_id TEXT);
            """)
            connection.execute("INSERT INTO threads VALUES (?, ?, 0, NULL, 'vscode', 'user')",
                               (SID, str(self.rollout)))
        self.settings = stack.enter_context(patch("monitor_app.codex_auto_resume.load_preferences"))
        self.settings.return_value = Preferences(codex_auto_resume_since=self.since)
        stack.enter_context(patch("monitor_app.codex_auto_resume.find_codex_executable", return_value="codex.exe"))
        self.command = stack.enter_context(patch("monitor_app.codex_auto_resume.subprocess.run", return_value=subprocess.CompletedProcess([], 0)))
        self.resume = self.worker()
        self.exhausted = (Quota("5h", 0, self.deadline, 300), Quota("7d", 62, self.now + 3600, 10080))
        self.restored = (Quota("5h", 99, self.now + 17000, 300), self.exhausted[1])

    def worker(self):
        return CodexAutoResume(self.status, self.pool, codex_home=self.home)

    def save_entry(self):
        save_status_data({"sessions": {SID: self.entry}}, self.status)

    def append(self, kind, payload):
        with self.rollout.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": kind, "payload": payload, "timestamp":
                                    datetime.fromtimestamp(self.stopped_at, timezone.utc).isoformat()}) + "\n")

    def arm(self):
        self.resume.observe(self.exhausted, self.stopped_at, self.since)

    def restore(self, worker=None):
        return (worker or self.resume).observe(self.restored, self.now, self.since)[1]

    def test_default_off_and_existing_failure_is_outside_new_opt_in(self):
        self.assertEqual(normalize_preferences({}).codex_auto_resume_since, 0)
        self.assertEqual(normalize_preferences({"codex_auto_resume_since": True}).codex_auto_resume_since, 0)
        self.resume.observe(self.exhausted, self.stopped_at, 0)
        self.resume.observe(self.exhausted, self.stopped_at, self.stopped_at + 1)
        self.restore()
        self.command.assert_not_called()
        self.assertFalse(self.resume.journal.exists())

    def test_only_confirmed_matching_reset_triggers_once_even_after_restart(self):
        self.arm()
        for quotas, measured in (
            (self.exhausted, self.now),
            (self.restored, self.deadline - 1),
            ((self.restored[0], Quota("7d", 0, self.now + 3600, 10080)), self.now),
            ((self.restored[1],), self.now),
            ((self.restored[0],), self.now),
        ):
            self.resume.observe(quotas, measured, self.since)
        self.command.assert_not_called()
        worker = self.worker()
        self.assertEqual(self.restore(worker), {(SID, TURN)})
        self.assertEqual(self.restore(self.worker()), {(SID, TURN)})
        self.command.assert_called_once()
        args = self.command.call_args.args[0]
        self.assertEqual(args[1:4], ["queue", "--thread", SID])
        self.assertEqual(args[-1], "--resume")
        snapshot = summarize_codex_status({"sessions": {SID: self.entry}}, resume_checks=frozenset({(SID, TURN)}))
        self.assertEqual(next(row.idle_reason for row in snapshot.items if row.session_id == SID), "resume_check")

    @unittest.skipUnless(os.name == "nt", "Windows extended-length path")
    def test_windows_extended_rollout_path_can_resume(self):
        with closing(sqlite3.connect(self.home / "state_99.sqlite")) as connection, connection:
            connection.execute("UPDATE threads SET rollout_path = ?", ("\\\\?\\" + str(self.rollout),))
        self.arm()
        self.assertEqual(self.restore(), {(SID, TURN)})
        self.restore(self.worker())
        self.command.assert_called_once()

    def test_rollout_outside_the_sessions_directory_is_rejected(self):
        other = self.root / "rollout.jsonl"
        other.write_bytes(self.rollout.read_bytes())
        with closing(sqlite3.connect(self.home / "state_99.sqlite")) as connection, connection:
            connection.execute("UPDATE threads SET rollout_path = ?", (str(other),))
        self.arm()
        self.assertFalse(self.restore())
        self.command.assert_not_called()

    def test_concurrent_workers_reserve_only_once(self):
        self.arm()
        first = self.pool.submit(self.restore, self.worker())
        second = self.pool.submit(self.restore, self.worker())
        self.assertEqual(first.result(5), {(SID, TURN)})
        self.assertEqual(second.result(5), {(SID, TURN)})
        self.command.assert_called_once()

    def test_manual_reopen_from_status_or_rollout_prevents_automatic_resume(self):
        self.arm()
        self.entry.update(state="working", turn_id="manual-turn")
        self.save_entry()
        self.restore()
        self.entry.update(state="idle", turn_id=TURN)
        self.save_entry()
        self.append("event_msg", {"type": "user_message", "message": "manual"})
        self.restore()
        self.command.assert_not_called()

    def test_manual_reopen_during_claim_does_not_leave_a_false_resume_hint(self):
        self.arm()
        with patch.object(self.resume, "_still_paused", side_effect=[True, False]):
            self.assertFalse(self.restore())
        self.command.assert_not_called()
        journal = json.loads(self.resume.journal.read_text(encoding="utf-8"))
        self.assertFalse(journal["sessions"][f"{SID}:{TURN}"]["attempted"])

    def test_timeout_does_not_replay(self):
        self.arm()
        self.command.side_effect = subprocess.TimeoutExpired("codex", 12)
        with self.assertLogs(level="WARNING"):
            self.assertEqual(self.restore(), {(SID, TURN)})
        self.restore(self.worker())
        self.command.assert_called_once()

    def test_disabling_after_pause_prevents_resume(self):
        self.arm()
        self.settings.return_value = Preferences()
        self.assertFalse(self.restore())
        self.command.assert_not_called()

    def test_noninteractive_and_archived_threads_do_not_resume(self):
        self.arm()
        with closing(sqlite3.connect(self.home / "state_99.sqlite")) as connection, connection:
            connection.execute("UPDATE threads SET source = 'exec'")
        self.restore()
        with closing(sqlite3.connect(self.home / "state_99.sqlite")) as connection, connection:
            connection.execute("UPDATE threads SET source = 'vscode', archived = 1")
        self.restore()
        self.command.assert_not_called()
