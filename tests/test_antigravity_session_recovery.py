"""Exercise Antigravity discovery against temporary summaries and transcript logs."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest

from monitor_app.antigravity_reply import TRANSCRIPT_TAIL_BYTES
from monitor_app.antigravity_hook import summarize_antigravity_status
from monitor_app.antigravity_session_recovery import discover
from monitor_app.session_discovery import recover
from monitor_app.status_store import load_status_strict, save_status_data


def create_cli(tmp_path, directory="antigravity-cli"):
    root = tmp_path / ".gemini" / directory
    root.mkdir(parents=True)
    database = root / "conversation_summaries.db"
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.executescript("""
            CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY, title TEXT, parent_conversation_id TEXT,
                workspace_uris TEXT, status TEXT, not_fully_idle NUMERIC, killed NUMERIC,
                last_modified_time DATETIME, last_user_input_time DATETIME,
                last_user_input_step_index INTEGER, step_count INTEGER, source TEXT
            );
            CREATE INDEX idx_conversation_summaries_last_modified_time
                ON conversation_summaries(last_modified_time);
        """)
    return tmp_path, root, database


def save(cli, sid, steps, *, modified, user_at, index=-1, busy=False, parent="", killed=False, torn=False, source=""):
    _, root, database = cli
    path = root / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    contents = "".join(json.dumps(step) + "\n" for step in steps)
    path.write_text(contents + ('{"step_index":' if torn else ""), encoding="utf-8")
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, "Test title", parent, json.dumps([root.as_uri()]), "CASCADE_RUN_STATUS_IDLE", busy, killed,
             datetime.fromtimestamp(modified, timezone.utc).isoformat(" "),
             "0001-01-01 00:00:00+00:00" if user_at is None else datetime.fromtimestamp(user_at, timezone.utc).isoformat(" "),
             index, steps[-1]["step_index"] + 1, source),
        )
    return path


def step(index, kind, timestamp, content, **details):
    return {
        "step_index": index, "type": kind, "content": content, "status": "DONE",
        "source": {"USER_INPUT": "USER_EXPLICIT", "PLANNER_RESPONSE": "MODEL"}.get(kind, "SYSTEM"),
        "created_at": datetime.fromtimestamp(int(timestamp), timezone.utc).isoformat().replace("+00:00", "Z"),
        **details,
    }


class AntigravityDiscoveryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cli = create_cli(Path(folder.name))

    def test_short_completion_uses_cli_workspace_and_parent_and_respects_hook_completion(self):
        cli = self.cli
        t = 1_800_000_000
        steps = [step(0, "USER_INPUT", t, "Say yes"), step(1, "PLANNER_RESPONSE", t, "Yes.", model="test-model")]
        save(cli, "child", steps, modified=t + 2, user_at=t + .25, parent="parent")
        save(cli, "removed", steps, modified=t + 2, user_at=t + .25, killed=True)

        entries = discover(cli[0], t - 5, {})
        assert set(entries) == {"child"}
        entry = entries["child"]
        assert (entry["state"], entry["unread_done"], entry["reply_preview"]) == ("done", True, "Yes.")
        assert (entry["prompt"], entry["parent_id"], entry["model"]) == ("Say yes", "parent", "test-model")
        assert entry["summary_source"] == "cli"
        assert Path(entry["workspace"]) == cli[1]
        assert entry["termination_reason"] == "NO_TOOL_CALL"
        assert "reply_step_floor" not in entry
        assert not discover(cli[0], t - 5, {"child": {"state": "done", "updated_at": t + 1}})
        assert not discover(cli[0], t - 5, {"child": {**entry, "unread_done": False}})
        assert not discover(cli[0], t + 3, {})


    def test_limit_failure_recovery_uses_only_the_latest_idle_turn(self):
        t = 1_800_000_000
        steps = [step(0, "USER_INPUT", t, "Start."),
                 step(1, "ERROR_MESSAGE", t + 1, "Your weekly usage limit reached", status="ERROR")]
        save(self.cli, "limited", steps, modified=t + 2, user_at=t, busy=True)
        working = discover(self.cli[0], t, {})
        self.assertEqual(working["limited"]["state"], "working")
        save(self.cli, "limited", steps, modified=t + 3, user_at=t)
        stopped = discover(self.cli[0], t, working)
        entry = stopped["limited"]
        self.assertEqual((entry["state"], entry["idle_reason"], entry["unread_done"]),
                         ("idle", "quota_exhausted", False))
        steps.append(step(2, "USER_INPUT", t + 4, "Next."))
        save(self.cli, "limited", steps, modified=t + 5, user_at=t + 4, index=2, busy=True)
        resumed = discover(self.cli[0], t, stopped)["limited"]
        self.assertEqual(resumed["state"], "working")
        self.assertNotIn("idle_reason", resumed)

    def test_confirmed_transcript_reason_enriches_an_already_idle_stop_without_reopening_it(self):
        t = time.time() - 10
        target = self.cli[0] / "antigravity-status.json"
        steps = [step(0, "USER_INPUT", t, "Start."),
                 step(1, "ERROR_MESSAGE", t + 1, "Too many requests", status="ERROR")]
        save(self.cli, "limited", steps, modified=t + 2, user_at=t)
        old = {"state": "idle", "termination_reason": "ERROR", "turn_input_step": 0,
               "updated_at": t + 3, "turn_started_at": t, "name": "Existing title", "unread_done": False,
               "summary_source": "cli"}
        save_status_data({"sessions": {"limited": old}}, target)
        self.assertEqual(recover("antigravity", target, self.cli[0], t - 1), 1)
        self.assertEqual(load_status_strict(target)["sessions"]["limited"], {**old, "idle_reason": "rate_limited"})

    def test_resume_reuses_session_and_never_reuses_previous_reply(self):
        cli = self.cli
        t = 1_800_000_000
        previous = [step(0, "USER_INPUT", t, "Earlier"), step(1, "PLANNER_RESPONSE", t + 1, "Old reply")]
        save(cli, "resume", previous, modified=t + 3, user_at=t, parent="parent")
        old = discover(cli[0], t - 1, {})
        resumed = previous + [step(2, "USER_INPUT", t + 10, "Continue")]
        save(cli, "resume", resumed, modified=t + 11, user_at=t + 10, index=2, busy=True)

        active = discover(cli[0], t + 8, old)["resume"]
        assert (active["state"], active["updated_at"], active["turn_input_step"]) == ("working", t + 11, 2)
        assert (active["started_at"], active["parent_id"], active["prompt"]) == (t, "parent", "Continue")
        assert not active["reply_preview"]
        assert not active["unread_done"]

        resumed.append(step(3, "PLANNER_RESPONSE", t + 12, "New reply"))
        save(cli, "resume", resumed, modified=t + 13, user_at=t + 10, index=2)
        final = discover(cli[0], t + 8, {"resume": active})["resume"]
        assert (final["state"], final["reply_preview"], final["unread_done"]) == ("done", "New reply", True)

    def test_app_delegation_has_system_start_without_user_input(self):
        app = create_cli(self.cli[0], "antigravity")
        t = 1_800_000_000
        system_start = step(0, "SYSTEM_MESSAGE", t, "Delegated work")
        no_input = None  # The fixture writes Go's zero time when a child has no user input.
        for sid, parent in (("done", "parent"), ("canceled", "parent"), ("killed", "parent"), ("independent", "")):
            save(app, sid, [system_start], modified=t + 1, user_at=no_input, busy=True, parent=parent)
        save(app, "cli-mirror", [system_start], modified=t + 1, user_at=no_input, busy=True, parent="parent",
             source="CORTEX_TRAJECTORY_SOURCE_CLI").unlink()
        active = discover(app[0], t, {})
        assert {sid: entry["state"] for sid, entry in active.items()} == {
            "done": "working", "canceled": "working", "killed": "working",
        }
        assert active["done"]["prompt"] == ""

        for sid, terminal in (
            ("done", step(1, "PLANNER_RESPONSE", t + 2, "Done.")),
            ("canceled", step(1, "GENERIC", t + 2, "", status="CANCELED")),
        ):
            save(app, sid, [system_start, terminal], modified=t + 3, user_at=no_input, parent="parent")
        partial_reply = step(1, "PLANNER_RESPONSE", t + 2, "Unsaved work.")
        save(app, "killed", [system_start, partial_reply], modified=t + 3, user_at=no_input, parent="parent", killed=True)
        completed = discover(app[0], t, active)
        assert (completed["done"]["state"], completed["done"]["reply_preview"]) == ("done", "Done.")
        assert completed["done"]["summary_source"] == "app"
        assert (completed["canceled"]["state"], completed["canceled"]["interrupted"]) == ("idle", True)
        assert not completed["canceled"]["unread_done"]
        assert (completed["killed"]["state"], completed["killed"]["interrupted"]) == ("idle", True)
        assert not completed["killed"]["reply_preview"]
        status = summarize_antigravity_status(
            {"sessions": {**completed, "parent": {"state": "working", "updated_at": t + 3}}},
            now=t + 3, db_path=app[2],
        )
        rows = {row.session_id: row for row in status.items}
        assert rows["done"].is_subagent and rows["done"].state == "done"
        assert rows["canceled"].is_subagent and rows["canceled"].interrupted
        assert rows["killed"].is_subagent and rows["killed"].interrupted


    def test_idle_after_cancelled_tool_does_not_emit_success(self):
        cli = self.cli
        t = 1_800_000_000
        steps = [
            step(0, "USER_INPUT", t, "Earlier"),
            step(1, "PLANNER_RESPONSE", t + 1, "Old reply"),
            step(2, "USER_INPUT", t + 2, "Run a tool"),
            step(3, "PLANNER_RESPONSE", t + 3, "I'll check", tool_calls=[{"name": "run_command"}]),
            step(4, "GENERIC", t + 4, "", status="CANCELED"),
        ]
        save(cli, "cancelled", steps, modified=t + 5, user_at=t + 2, index=2)
        entry = discover(cli[0], t - 5, {})["cancelled"]
        assert (entry["state"], entry["unread_done"], entry["reply_preview"]) == ("idle", False, "")


    def test_partial_recent_transcript_is_pending_until_flushed(self):
        cli = self.cli
        t = int(time.time()) - 4
        steps = [step(0, "USER_INPUT", t, "Go"), step(1, "PLANNER_RESPONSE", t + 1, "Ready")]
        path = save(cli, "flush", steps[:1], modified=t + 3, user_at=t, torn=True)
        pending = set()
        assert not discover(cli[0], t - 5, {}, pending=pending)
        assert pending == {path}

        save(cli, "flush", steps, modified=t + 3, user_at=t)
        pending.clear()
        assert discover(cli[0], t - 5, {}, pending=pending)["flush"]["reply_preview"] == "Ready"
        assert not pending


    def test_bounded_tail_uses_indexed_input_floor_for_long_turn(self):
        cli = self.cli
        t = 1_800_000_000
        steps = [
            step(4, "USER_INPUT", t, "Prompt", attachment="x" * TRANSCRIPT_TAIL_BYTES),
            step(5, "PLANNER_RESPONSE", t + 1, "Final"),
        ]
        save(cli, "long", steps, modified=t + 2, user_at=t, index=4)
        entry = discover(cli[0], t - 1, {})["long"]
        assert (entry["state"], entry["reply_preview"], entry["prompt"]) == ("done", "Final", "")
