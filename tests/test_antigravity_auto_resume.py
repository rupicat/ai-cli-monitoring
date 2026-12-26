"""Verify guarded Antigravity CLI continuations without sending model requests."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from monitor_app.antigravity_auto_resume import AntigravityAutoResume
from monitor_app.antigravity_hook import summarize_antigravity_status
from monitor_app.monitor_preferences import Preferences, normalize_preferences
from monitor_app.monitor_usage import Quota
from monitor_app.status_store import save_status_data


SID = "12345678-1234-4234-a234-123456789abc"
MODEL = "gemini-4-hydrogen-low"


class AntigravityAutoResumeTests(unittest.TestCase):
    def setUp(self):
        contexts = ExitStack()
        self.addCleanup(contexts.close)
        self.path = Path(contexts.enter_context(TemporaryDirectory()))
        self.pool = contexts.enter_context(ThreadPoolExecutor(max_workers=2))
        self.status = self.path / "antigravity-status.json"
        self.cli = self.path / "antigravity-cli"
        self.workspace = self.path / "Workspace"
        self.workspace.mkdir()
        self.transcript = self.cli / "brain" / SID / ".system_generated" / "logs" / "transcript.jsonl"
        self.transcript.parent.mkdir(parents=True)
        self.db = self.cli / "conversation_summaries.db"
        self.now = int(time.time())
        self.enabled = self.now - 100
        self.input_at = self.now - 85
        self.failed_at = self.now - 80
        self.deadline = self.now - 40
        self.entry = {
            "state": "idle", "summary_source": "cli", "model": MODEL, "termination_reason": "ERROR",
            "idle_reason": "quota_exhausted", "updated_at": self.failed_at, "turn_input_step": 0,
            "workspace": str(self.workspace),
        }
        self.save_entry()
        self.turn()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""CREATE TABLE conversation_summaries (
                           conversation_id TEXT, workspace_uris TEXT, last_user_input_step_index INT,
                           last_user_input_time TEXT, step_count INT, status TEXT, not_fully_idle INT,
                           killed INT, parent_conversation_id TEXT, source TEXT, agent_name TEXT)""")
            db.execute("INSERT INTO conversation_summaries VALUES (?, ?, 0, ?, 2, 'CASCADE_RUN_STATUS_IDLE', 0, 0, '', '', '')",
                       (SID, json.dumps([self.workspace.as_uri()]), self.timestamp(self.input_at)))
        settings = contexts.enter_context(patch("monitor_app.antigravity_auto_resume.load_preferences"))
        settings.return_value = Preferences(antigravity_auto_resume_since=self.enabled)
        contexts.enter_context(patch("monitor_app.antigravity_auto_resume.find_agy_executable", return_value="agy-test.exe"))
        self.process = Mock()
        self.process.wait.return_value = 0
        self.process.poll.return_value = 0
        self.command = contexts.enter_context(patch("monitor_app.antigravity_auto_resume.launch_agy", return_value=self.process))
        self.worker = self.new_worker()
        self.blocked = (Quota("", 0, self.deadline, 300), Quota("", 100, self.now + 3600, 10080))
        self.restored = (Quota("", 100, self.now + 17700, 300), self.blocked[1])

    def timestamp(self, value):
        return datetime.fromtimestamp(value, timezone.utc).isoformat()

    def turn(self, model=MODEL, error="Your weekly usage limit reached"):
        records = (
            {"type": "USER_INPUT", "step_index": 0, "status": "DONE", "source": "USER_EXPLICIT",
             "created_at": self.timestamp(self.input_at)},
            {"type": "ERROR_MESSAGE", "step_index": 1, "status": "ERROR", "model": model,
             "content": error, "created_at": self.timestamp(self.failed_at)},
        )
        self.transcript.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")

    def new_worker(self):
        return AntigravityAutoResume(self.status, self.pool, cli_home=self.cli)

    def save_entry(self):
        save_status_data({"sessions": {SID: self.entry}}, self.status)

    def arm(self):
        self.worker.observe(self.blocked, self.failed_at, self.enabled)

    def restore(self, worker=None, quotas=None):
        return (worker or self.worker).observe(quotas or self.restored, self.now, self.enabled)[1]

    def test_default_off_and_only_after_matching_reset(self):
        self.assertEqual(normalize_preferences({}).antigravity_auto_resume_since, 0)
        self.worker.observe(self.blocked, self.failed_at, 0)
        self.restore()
        self.command.assert_not_called()
        self.arm()
        for quotas in ((self.restored[1],), self.blocked, (self.restored[0], Quota("", 0, self.now + 3600, 10080))):
            self.restore(quotas=quotas)
        self.command.assert_not_called()
        self.assertEqual(self.restore(self.new_worker()), {(SID, "0")})
        self.restore(self.new_worker())
        self.command.assert_called_once()
        argv, cwd, _ = self.command.call_args.args
        self.assertEqual(argv[1:5], ["--conversation", SID, "--model", MODEL])
        self.assertEqual(cwd, str(self.workspace.resolve()))
        self.assertIn("--sandbox", argv)
        self.assertIn("--print", argv)

    def test_concurrent_monitors_launch_only_once(self):
        self.arm()
        first = self.pool.submit(self.restore, self.new_worker())
        second = self.pool.submit(self.restore, self.new_worker())
        self.assertEqual(first.result(5), {(SID, "0")})
        self.assertEqual(second.result(5), {(SID, "0")})
        self.command.assert_called_once()

    def test_manual_resume_in_the_transcript_precedes_index_and_hook(self):
        self.arm()
        with self.transcript.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": "USER_INPUT", "status": "DONE", "source": "USER_EXPLICIT",
                                     "step_index": 2, "created_at": self.timestamp(self.now)}) + "\n")
        self.assertFalse(self.restore())
        self.command.assert_not_called()

    def test_manual_resume_detected_in_cli_index_even_when_hook_is_stale(self):
        self.arm()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE conversation_summaries SET not_fully_idle = 1, last_user_input_step_index = 2")
        self.assertFalse(self.restore())
        self.command.assert_not_called()

    def test_quota_failure_model_unknown_or_non_gemini_or_only_429_is_ineligible(self):
        self.arm()
        self.turn(model="")
        self.restore()
        self.turn(model="claude-opus-5-5-high")
        self.restore()
        self.turn(error="429 Too many requests")
        self.restore()
        self.command.assert_not_called()

    def test_app_session_child_and_custom_cli_agent_do_not_resume(self):
        for fields in ({"summary_source": "app"}, {"parent_id": SID}):
            original = self.entry.copy()
            self.entry.update(fields)
            self.save_entry()
            self.arm()
            self.restore()
            self.entry = original
            self.save_entry()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE conversation_summaries SET agent_name = 'custom'")
        self.arm()
        self.restore()
        self.command.assert_not_called()

    def test_database_busy_in_final_check_does_not_consume_the_unsent_attempt(self):
        self.arm()
        with patch.object(self.worker, "_still_paused", side_effect=[True, sqlite3.OperationalError("busy")]):
            self.assertFalse(self.restore())
        self.command.assert_not_called()
        self.assertEqual(self.restore(), {(SID, "0")})
        self.command.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows extended-length path")
    def test_extended_windows_workspace_matches_the_indexed_file_uri(self):
        self.entry["workspace"] = "\\\\?\\" + str(self.workspace)
        self.save_entry()
        self.arm()
        self.assertEqual(self.restore(), {(SID, "0")})
        self.restore(self.new_worker())
        self.command.assert_called_once()

    def test_original_workspace_must_be_unambiguous(self):
        self.arm()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE conversation_summaries SET workspace_uris = ?",
                       (json.dumps([self.workspace.as_uri(), self.path.as_uri()]),))
        self.assertFalse(self.restore())
        self.command.assert_not_called()

    def test_uncertain_start_is_never_replayed(self):
        self.arm()
        self.command.side_effect = OSError("test launch failure")
        with self.assertLogs(level="WARNING"):
            checks = self.restore()
        self.assertEqual(checks, {(SID, "0")})
        self.restore(self.new_worker())
        self.command.assert_called_once()
        status = summarize_antigravity_status({"sessions": {SID: self.entry}}, resume_checks=checks)
        self.assertEqual(next(row.idle_reason for row in status.items if row.session_id == SID), "resume_check")
