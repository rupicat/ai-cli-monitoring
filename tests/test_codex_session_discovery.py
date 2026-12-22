"""Verify Codex session discovery and recovery from its index and rollouts."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from monitor_app.codex_session_recovery import CodexSubagentTracker, discover


NOW = 1_797_083_000


class CodexSessionDiscoveryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.codex = self.home / ".codex"
        self.rollouts = self.codex / "sessions" / "2026/12/12"
        self.rollouts.mkdir(parents=True)
        self.db = sqlite3.connect(self.codex / "state_5.sqlite")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE threads (
                id TEXT PRIMARY KEY, rollout_path TEXT, updated_at INTEGER, created_at INTEGER,
                cwd TEXT, name TEXT, thread_source TEXT, source TEXT, model TEXT, reasoning_effort TEXT,
                first_user_message TEXT, archived INTEGER, attached_thread_parent_id TEXT
            );
            CREATE INDEX idx_threads_updated_at ON threads(updated_at DESC, id DESC);
            CREATE TABLE thread_spawn_edges (child_thread_id TEXT PRIMARY KEY);
        """)

    def write_rollout(self, sid, records, *, source="vscode", thread_source="user",
                      index_updated=NOW, cwd=None, first_prompt="Request", name="Chat",
                      header_id=None, archived=0, attached_to=None):
        transcript = self.rollouts / f"{sid}.jsonl"
        with transcript.open("w", encoding="utf-8") as stream:
            header = {"type": "session_meta", "payload": {"id": header_id or sid}}
            stream.write(json.dumps(header) + "\n")
            for timestamp, kind, payload in records:
                record = {"type": kind, "payload": payload,
                          "timestamp": datetime.fromtimestamp(timestamp, timezone.utc).isoformat()}
                stream.write(json.dumps(record) + "\n")
        self.db.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            sid, str(transcript), index_updated, NOW - 7200, str(cwd or self.home / "repo"), name,
            thread_source, source, "native-model", "high", first_prompt, archived, attached_to,
        ))
        self.db.commit()
        return str(transcript)

    @staticmethod
    def event(kind, turn, timestamp, **fields):
        return timestamp, "event_msg", {"type": kind, "turn_id": turn, **fields}

    def test_recent_index_without_lifecycle_requests_a_retry(self):
        path = self.write_rollout("staged", [])
        pending = set()
        with patch("monitor_app.codex_session_recovery.time.time", return_value=NOW):
            self.assertEqual(discover(self.home, NOW - 3, {}, pending=pending), {})
        self.assertEqual(pending, {Path(path)})

    def test_active_resumed_and_finished_independent_turns(self):
        start = self.event("task_started", "resumed", NOW - 2)
        prompt = (NOW - 1, "response_item", {"role": "user", "type": "message",
                                            "content": [{"type": "input_text", "text": "Current turn"}]})
        context = (NOW - 1, "turn_context", {"turn_id": "resumed", "model": "current", "effort": "medium"})
        self.write_rollout("active", [self.event("task_complete", "previous", NOW - 3), start, prompt, context])
        self.write_rollout("finished", [start, self.event("task_complete", "resumed", NOW,
                                                         last_agent_message="Finished successfully.")],
                           source="exec", thread_source="claude-pm")
        self.write_rollout("interrupted", [start, self.event("turn_aborted", "resumed", NOW)])

        found = discover(self.home, NOW - 10, {})
        self.assertEqual(set(found), {"active", "finished", "interrupted"})
        row = found["active"]
        self.assertEqual((row["state"], row["turn_id"], row["updated_at"]), ("working", "resumed", NOW - 2))
        self.assertEqual((row["prompt"], row["model"], row["reasoning_effort"]), ("Current turn", "current", "medium"))
        self.assertEqual(row["started_at"], NOW - 7200)
        row = found["finished"]
        self.assertEqual((row["state"], row["unread_done"], row["reply_preview"], row["thread_source"]),
                         ("done", True, "Finished successfully.", "claude-pm"))
        self.assertEqual((row["model"], row["reasoning_effort"]), ("native-model", "high"))
        row = found["interrupted"]
        self.assertEqual((row["state"], row["unread_done"], row["interrupted"]), ("idle", False, True))

    def test_guardians_archived_background_and_stale_are_excluded(self):
        start = [self.event("task_started", "turn", NOW - 1)]
        self.write_rollout("archived", start, archived=1)
        self.write_rollout("attached", start, attached_to="parent")
        self.write_rollout("guardian", start, thread_source="guardian_review")
        self.write_rollout("child-source", start, source='{"subagent":{"thread_spawn":{}}}')
        self.write_rollout("child-edge", start)
        self.db.execute("INSERT INTO thread_spawn_edges VALUES (?)", ("child-edge",))
        self.db.commit()
        self.write_rollout("memory", start, thread_source=None, cwd=self.codex / "memories",
                           first_prompt="## Memory Writing Agent: Phase 1")
        self.write_rollout("normal-memory-folder", start, cwd=self.codex / "memories",
                           first_prompt="Review these notes")
        self.write_rollout("app-generated", start, first_prompt="This is an app-generated request")
        self.write_rollout("wrong-transcript", start, header_id="unrelated")
        self.write_rollout("missing-lifecycle", [])
        self.write_rollout("old-event", [self.event("task_started", "old", NOW - 20)])
        self.write_rollout("old-index", start, index_updated=NOW - 20)
        self.assertEqual(set(discover(self.home, NOW - 10, {})), {"normal-memory-folder"})

    def test_known_hook_wins_and_missed_terminal_keeps_same_turn_context(self):
        stop = [self.event("task_complete", "turn", NOW, last_agent_message="Final.")]
        transcript = self.write_rollout("known-active", stop)
        self.write_rollout("known-done", stop)
        self.write_rollout("hook-only", stop)
        known = {
            "known-active": {"transcript": transcript, "state": "working", "updated_at": NOW - 2},
            "known-done": {"state": "done", "updated_at": NOW - 1, "turn_id": "turn", "unread_done": False},
            "hook-only": {"state": "waiting", "updated_at": NOW - 1, "turn_id": "turn",
                          "prompt": "Current user request", "waiting_id": "approval", "pending_requests": [["approval"]]},
        }
        found = discover(self.home, NOW - 10, known)
        self.assertEqual(set(found), {"hook-only"})
        entry = found["hook-only"]
        self.assertEqual((entry["state"], entry["prompt"], entry["pending_requests"]),
                         ("done", "Current user request", []))
        self.assertNotIn("waiting_id", entry)

    def test_new_turn_replaces_a_hook_only_turn_with_the_same_state(self):
        self.db.execute("DROP INDEX idx_threads_updated_at")
        self.write_rollout("resumed", [self.event("task_started", "next", NOW)])
        self.write_rollout("finished", [self.event("task_complete", "next", NOW)])
        known = {
            "resumed": {"state": "working", "updated_at": NOW - 1, "turn_id": "previous"},
            "finished": {"state": "done", "updated_at": NOW - 1, "turn_id": "previous", "unread_done": True},
        }
        found = discover(self.home, NOW - 10, known)
        self.assertEqual({sid: (entry["turn_id"], entry["state"]) for sid, entry in found.items()},
                         {"resumed": ("next", "working"), "finished": ("next", "done")})


class TranscriptAppendTests(unittest.TestCase):
    def test_ordinary_output_reuses_cached_activity_and_completion_invalidates_it(self):
        with TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "log.jsonl"
            transcript.write_bytes(b'{"type":"event_msg","payload":{"type":"task_started"}}\n')
            tracker = CodexSubagentTracker()
            with patch("monitor_app.codex_session_recovery._transcript_update", return_value={"state": "working"}) as scan:
                self.assertEqual(tracker._read_activity("agent", str(transcript)), {"state": "working"})
                with transcript.open("ab") as stream:
                    stream.write(b'{"type":"response_item","payload":{"role":"assistant"}}\n')
                self.assertEqual(tracker._read_activity("agent", str(transcript)), {"state": "working"})
                self.assertEqual(scan.call_count, 1)

                scan.return_value = {"state": "done"}
                with transcript.open("ab") as stream:
                    stream.write(b'{"type":"event_msg","payload":{"type":"task_complete"}}\n')
                self.assertEqual(tracker._read_activity("agent", str(transcript)), {"state": "done"})
                self.assertEqual(scan.call_count, 2)

    def test_large_tool_output_keeps_child_working_until_a_real_lifecycle_event(self):
        with TemporaryDirectory() as directory:
            transcript = Path(directory) / "child.jsonl"
            tracker = CodexSubagentTracker(Path(directory))
            now = time.time()
            index_row = ("child", "parent", "agent", "/root/agent", "model", "", directory,
                         str(transcript), now, now, "open")

            def append(record_type, **payload):
                record = {"type": record_type, "timestamp": datetime.now(timezone.utc).isoformat(),
                          "payload": payload}
                with transcript.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(record) + "\n")

            def refresh():
                tracker.next_check = 0
                with patch.object(tracker, "_read_index", return_value=[index_row]):
                    tracker.refresh({"sessions": {}}, ("child",))
                return tracker.entries["child"]

            append("event_msg", type="task_started", turn_id="one")
            append("event_msg", type="agent_message", phase="commentary", message="First progress.")
            self.assertEqual(refresh()["start_preview"], "First progress.")
            append("response_item", type="function_call_output", output="x" * (4 * 1024 * 1024))
            child = refresh()
            self.assertEqual((child["state"], child["start_preview"]), ("working", "First progress."))

            append("event_msg", type="task_complete", turn_id="one", last_agent_message="Done.")
            child = refresh()
            self.assertEqual((child["state"], child["reply_preview"]), ("done", "Done."))
            append("event_msg", type="task_started", turn_id="two")
            child = refresh()
            self.assertEqual((child["state"], child["start_preview"], child["reply_preview"]),
                             ("working", "", ""))
