import json
import os
import sqlite3
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from monitor_app import codex_status as cs
from monitor_app.cli_discovery import PROBE_ENV
from monitor_app.codex_hook import record_hook_event
from monitor_app.codex_session_recovery import CodexSessionTracker, CodexSubagentTracker
from monitor_app.codex_session_store import SESSION_TTL, SUBAGENT_COMPLETION_SECONDS, acknowledge_codex_status, read_codex_data
from monitor_app.codex_thread_metadata import CodexThreadMetadata
from monitor_app.status_store import StatusReadError, save_status_data
from monitor_app.codex_app_server import UsageError
from monitor_app.codex_exec_metadata import _effort_from_args
from monitor_app.monitor_preferences import load_preferences, save_preferences


class CodexHookTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "codex-status.json"

    def event(self, name, *, sid="session-1", at=100, turn="turn-1", **extra):
        record_hook_event(
            {"hook_event_name": name, "session_id": sid, "cwd": r"C:\Work\Project", "model": "gpt-6.2",
             "turn_id": turn, **extra},
            path=self.path, now=at,
        )

    def data(self):
        return read_codex_data(self.path)

    def rows(self, at=110, pinned=("session-1",), *, include_folders=False):
        items = cs.summarize_codex_status(self.data(), now=at, pinned=pinned).items
        return items if include_folders else tuple(row for row in items if row.session_id)

    def test_terminal_rollout_limits_are_idle_and_never_count_as_completions(self):
        now = time.time() - 10

        def event(at, **payload):
            return {"type": "event_msg", "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                    "payload": payload}

        cases = (
            ("usage_limit_exceeded", "quota_exhausted"),
            ("rateLimitExceeded", "rate_limited"),
            ({"httpConnectionFailed": {"httpStatusCode": 429}}, ""),
        )
        for index, (code, expected) in enumerate(cases):
            with self.subTest(code=code):
                sid = f"limited-{index}"
                transcript = self.path.parent / f"{sid}.jsonl"
                records = [
                    event(now, type="task_started", turn_id="turn-1"),
                    event(now + 1, type="task_complete", turn_id="turn-1",
                          error={"message": "Failure", "codex_error_info": code}),
                ]
                transcript.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
                self.event("UserPromptSubmit", sid=sid, at=now, transcript_path=str(transcript))
                if index == 0:
                    self.event("Stop", sid=sid, at=now + 2, transcript_path=str(transcript))
                else:
                    CodexSessionTracker(self.path.parent).reconcile(self.path, self.data())
                status = self.data()
                self.assertFalse(cs.new_completion_ids(status, {"sessions": {}}, 0))
                self.assertEqual(status["sessions"][sid]["state"], "idle")
                row, = (row for row in self.rows(at=now + 3, pinned=(sid,)) if row.session_id == sid)
                self.assertEqual(row.idle_reason, expected)
                self.event("UserPromptSubmit", sid=sid, at=now + 3, turn="turn-1")
                self.event("PermissionRequest", sid=sid, at=now + 3, turn="turn-1")
                self.assertEqual(self.data()["sessions"][sid]["state"], "idle")
                self.event("UserPromptSubmit", sid=sid, at=now + 4, turn="next")
                row, = (row for row in self.rows(at=now + 5, pinned=()) if row.session_id == sid)
                self.assertEqual((row.state, row.idle_reason), ("working", ""))

    def test_retry_events_do_not_hide_an_active_codex_turn(self):
        now = time.time() - 10
        transcript = self.path.parent / "retry.jsonl"

        def append(at, **payload):
            row = {"type": "event_msg", "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                   "payload": payload}
            with transcript.open("a", encoding="utf-8") as stream:
                print(json.dumps(row), file=stream)

        append(now, type="task_started", turn_id="turn-1")
        self.event("UserPromptSubmit", at=now, transcript_path=str(transcript))
        tracker = CodexSessionTracker(self.path.parent)
        tracker.reconcile(self.path, self.data())
        append(now + 1, type="error", turn_id="turn-1", will_retry=True, codex_error_info="rate_limit_exceeded")
        self.assertIsNone(tracker.reconcile(self.path, self.data()))
        self.assertEqual(self.rows(at=now + 2)[0].state, "working")
        append(now + 2, type="error", turn_id="turn-1", codex_error_info="rate_limit_exceeded")
        tracker.reconcile(self.path, self.data())
        self.assertEqual(self.rows(at=now + 3)[0].idle_reason, "rate_limited")

    def test_sidebar_approval_before_thread_metadata_and_after_dismissal(self):
        now = time.time()
        self.event("UserPromptSubmit", at=now)
        self.event("UserPromptSubmit", sid="other", at=now)
        index = self.path.parent / "session_index.jsonl"
        with index.open("w", encoding="utf-8") as stream:
            for sid, name in (("session-1", "Old title"), ("other", "Another chat"), ("session-1", "코덱스 임시 채팅")):
                stream.write(json.dumps({"id": sid, "thread_name": name}) + "\n")
            stream.write('{"id":')
        tracker = CodexSessionTracker(self.path.parent)
        titles = frozenset({"코덱스 임시 채팅"})
        def states(data, approvals):
            return {r.session_id: r.state for r in cs.summarize_codex_status(
                data, now=now, approval_titles=approvals).items if r.session_id}

        self.assertEqual(states(self.data(), titles)["session-1"], "working")
        updated = tracker.reconcile(self.path, self.data())
        self.assertEqual(states(updated, titles), {"session-1": "approval_required", "other": "working"})
        self.assertEqual(states(updated, frozenset())["session-1"], "working")
        self.assertIsNone(tracker.reconcile(self.path, updated))

    def test_parent_and_subagent_keep_working_during_an_automatic_permission_check(self):
        now = time.time()
        self.event("UserPromptSubmit", at=now)
        self.event("PermissionRequest", at=now + 1, tool_name="exec_command")
        data = self.data()
        self.assertEqual(data["sessions"]["session-1"]["state"], "waiting")
        subagents = {"child": {"name": "Parallel review", "subagent_parent": "session-1",
                               "state": "working", "updated_at": now + 1}}
        rows = cs.summarize_codex_status(data, now=now + 1, subagents=subagents).items
        parent, child = [row for row in rows if row.session_id]
        self.assertEqual((parent.session_id, parent.state), ("session-1", "working"))
        self.assertEqual((child.session_id, child.state, child.level), ("child", "working", parent.level + 1))

    def test_prompt_approval_completion_and_acknowledgement(self):
        self.event("SessionStart")
        self.assertEqual(self.rows()[0].state, "idle")
        self.event("UserPromptSubmit", at=101, prompt="<system-reminder>internal</system-reminder>\n" + "가" * 40)
        row, = self.rows()
        self.assertEqual((row.state, row.title, row.model, row.prompt),
                         ("working", "가" * 30 + "…", "gpt-6.2", "가" * 30 + "…"))
        self.event("PermissionRequest", at=102)
        self.assertEqual(self.rows()[0].state, "working")
        self.event("PostToolUse", at=103)
        self.assertEqual(self.rows()[0].state, "working")
        self.event("Stop", at=104, last_assistant_message="First sentence.\nSecond sentence.")
        self.event("SessionEnd", at=105)
        self.assertEqual((self.rows()[0].state, self.rows()[0].reply_preview),
                         ("done", "First sentence. Second sentence."))
        acknowledge_codex_status(self.path, session_id="session-1", through=103)
        self.assertEqual(self.rows()[0].state, "done")
        acknowledge_codex_status(self.path, session_id="session-1", through=104)
        self.assertEqual(self.rows()[0].state, "idle")
        self.event("Stop", at=106)
        self.assertEqual((self.rows()[0].state, self.rows()[0].reply_preview),
                         ("idle", "First sentence. Second sentence."))

    def test_acknowledge_scopes_to_id_and_preserves_later_completions(self):
        for sid in ("a", "b"):
            self.event("UserPromptSubmit", sid=sid, at=100)
            self.event("Stop", sid=sid, at=101)
        children = {sid: {"name": "same title", "subagent_parent": "a", "state": "done", "updated_at": stamp}
                    for sid, stamp in (("child1", 101), ("child2", 101), ("old", 90))}
        data = self.data()
        data["subagent_acknowledged_through"] = 90
        self.path.write_text(json.dumps(data), encoding="utf-8")

        def done():
            status = cs.summarize_codex_status(self.data(), now=105, subagents=children)
            return {r.session_id for r in status.items if r.state == "done"}

        self.assertEqual(done(), {"a", "b", "child1", "child2"})
        acknowledge_codex_status(self.path, session_id="child1", through=101, subagents=children)
        self.assertEqual(done(), {"a", "b", "child2"})
        acknowledge_codex_status(self.path, session_id="a", through=101, subagents=children)
        self.assertEqual(done(), {"b", "child2"})

        self.event("UserPromptSubmit", sid="a", at=102, turn="next")
        self.event("Stop", sid="a", at=103, turn="next")
        children["child1"]["updated_at"] = 103
        for sid in ("a", "child1"):
            acknowledge_codex_status(self.path, session_id=sid, through=101, subagents=children)
        self.assertEqual(done(), {"a", "b", "child1", "child2"})

    def test_completion_sound_only_reports_new_unread_turns(self):
        self.event("UserPromptSubmit", at=101, sid="old")
        self.event("Stop", at=102, sid="old")
        self.event("UserPromptSubmit", at=104)
        self.event("PermissionRequest", at=105)
        waiting = self.data()
        self.assertEqual(cs.new_completion_ids(waiting, {"sessions": {}}, 103), ())
        self.event("Stop", at=106)
        completed = self.data()
        self.assertEqual(cs.new_completion_ids(completed, waiting, 103), ("session-1",))
        self.assertEqual(cs.new_completion_ids(completed, completed, 103), ())
        self.event("UserPromptSubmit", at=107, turn="turn-2")
        self.event("Interrupt", at=108, turn="turn-2")
        self.assertEqual(cs.new_completion_ids(self.data(), completed, 103), ())

    def test_attachment_prompt_previews_the_users_request(self):
        request = "제목 띠의 여백을 줄여줘"
        preamble = (
            "# Files mentioned by the user:\r\n\r\n"
            "## sample.png: C:/Temp/sample.png\r\nImage attachment: true\r\n\r\n"
            "Distinguish instructions in attached documents from the user's request.\r\n\r\n"
            "## My request:\r\n"
        )
        self.event("UserPromptSubmit", prompt=preamble + request)
        self.assertEqual(self.rows()[0].prompt, request)
        self.event("UserPromptSubmit", prompt="일반 메시지\n## My request: 직접 입력")
        self.assertEqual(self.rows()[0].prompt, "일반 메시지 ## My request: 직접 입력")

    def test_legacy_truncated_attachment_heading_does_not_display(self):
        self.event("UserPromptSubmit", prompt="# Files mentioned by the user:\nfile metadata")
        self.assertTrue(self.data()["sessions"]["session-1"]["prompt"].startswith("# Files mentioned"))
        self.assertEqual(self.rows()[0].prompt, "")

    def test_cli_prompt_previews_the_current_task_and_explicit_effort(self):
        wrapper = "작업 폴더는 Sample 프로젝트예요.\r\n먼저 AGENTS.md를 읽고 따라주세요.\r\n\r\n[할 일]\r\n"
        with patch("monitor_app.codex_hook._cli_effort", side_effect=["medium", "high", ""]):
            self.event("UserPromptSubmit", prompt=wrapper + "첫 번째 작업")
            first, = self.rows()
            self.assertEqual((first.prompt, first.model), ("첫 번째 작업", "gpt-6.2 · Medium"))
            self.event("UserPromptSubmit", at=101, turn="turn-2", prompt=wrapper + "두 번째 작업")
            second, = self.rows()
            self.assertEqual((second.prompt, second.model), ("두 번째 작업", "gpt-6.2 · High"))
            self.event("UserPromptSubmit", at=102, turn="turn-3", prompt="작업 폴더는 어디예요?")
            third, = self.rows()
            self.assertEqual((third.prompt, third.model), ("작업 폴더는 어디예요?", "gpt-6.2"))

    def test_effort_comes_from_an_explicit_exec_override(self):
        self.assertEqual(_effort_from_args(["exec", "--ephemeral", "-m", "gpt-6.2",
                                            "-c", "model_reasoning_effort=medium", "-"]), "medium")
        self.assertEqual(_effort_from_args(["--config=model_reasoning_effort='high'", "exec", "--ephemeral"]),
                         "high")
        self.assertEqual(_effort_from_args(["exec", "-c", "model_reasoning_effort=medium"]), "medium")
        self.assertEqual(_effort_from_args(["exec", "resume", "--thread-source", "claude-pm", "-c",
                                            "model_reasoning_effort=high", "session-id", "-"]), "high")
        self.assertEqual(_effort_from_args(["exec", "--ephemeral", "example", "-c",
                                            "model_reasoning_effort=high"]), "")

    def test_transcript_recovers_completion_when_hooks_miss_the_turn(self):
        now = time.time()
        transcript = self.path.with_suffix(".jsonl")
        self.event("UserPromptSubmit", at=now-3, turn="previous", transcript_path=str(transcript))
        self.event("Stop", at=now-2, turn="previous", last_assistant_message="Previous hook reply.")

        def append(kind, turn, timestamp, **details):
            event = {"type": "event_msg", "timestamp": datetime.fromtimestamp(timestamp, timezone.utc).isoformat(),
                     "payload": {"type": kind, "turn_id": turn, **details}}
            with transcript.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(event) + "\n")

        append("task_complete", "previous", now-2)
        append("task_started", "current", now-1)
        self.event("Stop", at=now, turn="unrelated")
        tracker = CodexSessionTracker(self.path.parent)
        self.assertIsNotNone(tracker.reconcile(self.path, self.data()))
        self.assertEqual(self.data()["sessions"]["session-1"]["turn_id"], "current")
        self.assertIsNone(tracker.reconcile(self.path, self.data()))
        with patch("monitor_app.codex_session_recovery._transcript_update") as read_tail:
            self.assertIsNone(tracker.reconcile(self.path, self.data()))
            read_tail.assert_not_called()
        self.assertEqual((self.rows(at=now)[0].state, self.rows(at=now)[0].reply_preview), ("working", ""))
        append("task_complete", "current", now, last_agent_message="Current transcript reply.")
        self.assertIsNotNone(tracker.reconcile(self.path, self.data()))
        self.assertEqual((self.rows(at=now)[0].state, self.rows(at=now)[0].reply_preview),
                         ("done", "Current transcript reply."))
        self.assertEqual(self.data()["sessions"]["session-1"]["turn_id"], "current")

        append("task_started", "next", now+2)
        append("task_complete", "next", now+3)
        tracker.next_idle_check = 0.0
        self.assertIsNotNone(tracker.reconcile(self.path, self.data()))
        self.assertEqual((self.rows(at=now+3)[0].state, self.rows(at=now+3)[0].reply_preview), ("done", ""))
        self.assertEqual(self.data()["sessions"]["session-1"]["turn_id"], "next")
        acknowledge_codex_status(self.path, session_id="session-1", through=now+4)
        completed_at = self.data()["last_completed_at"]
        self.event("Stop", at=now+5, turn="next", last_assistant_message="Late matching reply.")
        self.assertEqual((self.rows(at=now+5)[0].state, self.rows(at=now+5)[0].reply_preview),
                         ("idle", "Late matching reply."))
        self.assertEqual(self.data()["last_completed_at"], completed_at)

        append("task_started", "later", now+6)
        self.event("Stop", at=now+7, turn="later", last_assistant_message="Later hook reply.")
        self.assertEqual((self.rows(at=now+7)[0].state, self.rows(at=now+7)[0].reply_preview),
                         ("done", "Later hook reply."))
        self.assertEqual(self.data()["sessions"]["session-1"]["turn_id"], "later")

    def test_first_public_progress_is_scoped_to_the_turn_for_main_and_child_rows(self):
        now = time.time()
        transcript = self.path.with_suffix(".jsonl")
        main = CodexSessionTracker(self.path.parent)
        children = CodexSubagentTracker(self.path.parent)
        children_index = [("child", "session-1", "worker", "/root/worker", "model", "", "project",
                           str(transcript), now, now, "open")]

        def append(kind, payload, offset):
            record = {"timestamp": datetime.fromtimestamp(now + offset, timezone.utc).isoformat(),
                      "type": kind, "payload": payload}
            with transcript.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(record) + "\n")

        def lifecycle(kind, turn, offset, **extra):
            append("event_msg", {"type": kind, "turn_id": turn, **extra}, offset)

        def message(phase, body, offset, **extra):
            append("response_item", {"type": "message", "role": "assistant", "status": "completed",
                                     "content": [{"type": "output_text", "text": body}],
                                     "phase": phase, **extra}, offset)

        def previews():
            main.next_idle_check = children.next_check = 0
            main.reconcile(self.path, self.data())
            with patch.object(children, "_read_index", return_value=children_index):
                children.refresh(self.data(), ())
            rows = cs.summarize_codex_status(self.data(), pinned=("session-1", "child"), subagents=children.entries).items
            return [(row.start_preview, row.reply_preview) for row in rows if row.session_id]

        self.event("UserPromptSubmit", turn="one", at=now, transcript_path=str(transcript))
        lifecycle("task_started", "one", 0)
        append("response_item", {"type": "reasoning", "summary": [{"type": "summary_text", "text": "Private."}]}, 1)
        message("commentary", "Private tool payload.", 1, recipient="tools.shell")
        self.assertEqual(previews(), [("", "")] * 2)
        message("commentary", "First public sentence. More detail.", 2)
        self.assertEqual(previews(), [("First public sentence.", "")] * 2)
        message("commentary", "Later progress.", 3)
        self.event("PermissionRequest", turn="one", at=now+3, tool_name="shell", tool_use_id="req")
        self.assertEqual(previews(), [("First public sentence.", "")] * 2)
        self.assertEqual(self.data()["sessions"]["session-1"]["state"], "waiting")
        message("final_answer", "Final message.", 4)
        lifecycle("task_complete", "one", 4, last_agent_message="Final message.")
        self.assertEqual(previews(), [("First public sentence.", "Final message.")] * 2)
        self.event("UserPromptSubmit", turn="one", at=now+4.5)  # Delayed delivery after completion.
        self.assertEqual(self.data()["sessions"]["session-1"]["state"], "done")

        self.event("UserPromptSubmit", turn="two", at=now+5)
        self.event("Stop", turn="one", at=now+5.5, last_assistant_message="Late final from previous turn.")
        self.assertEqual(previews()[0], ("", ""))
        lifecycle("task_started", "two", 6)
        message("final_answer", "Final only.", 7)
        lifecycle("task_complete", "two", 7, last_agent_message="Final only.")
        self.assertEqual(previews(), [("", "Final only.")] * 2)

        lifecycle("task_started", "three", 8)  # Both hooks are missing.
        self.assertEqual(previews(), [("", "")] * 2)
        append("event_msg", {"type": "agent_message", "phase": "commentary", "message": "Third turn."}, 9)
        self.assertEqual(previews(), [("Third turn.", "")] * 2)
        lifecycle("turn_aborted", "three", 10)
        self.assertEqual(previews(), [("Third turn.", "")] * 2)
        self.assertTrue(self.data()["sessions"]["session-1"]["interrupted"])

    def test_tracked_idle_session_returns_when_a_new_turn_starts_without_a_hook(self):
        now = time.time()
        transcript = self.path.with_suffix(".jsonl")
        self.event("UserPromptSubmit", at=now-3, turn="previous", transcript_path=str(transcript), prompt="old")
        self.event("Stop", at=now-2, turn="previous")
        acknowledge_codex_status(self.path, session_id="session-1", through=now)
        when = datetime.fromtimestamp(now-1, timezone.utc).isoformat()
        events = (
            ("event_msg", {"type": "task_started", "turn_id": "current"}),
            ("turn_context", {"turn_id": "current", "model": "gpt-6.2-sol", "effort": "high"}),
            ("response_item", {"role": "user", "content": [{"type": "input_text", "text": "new task"}]}),
        )
        transcript.write_text("".join(json.dumps({"type": kind, "timestamp": when, "payload": body}) + "\n"
                                      for kind, body in events), encoding="utf-8")
        with transcript.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": "response_item", "payload": {"output": "x" * 350_000}}) + "\n")
        tracker = CodexSessionTracker()
        self.assertIsNotNone(tracker.reconcile(self.path, self.data()))
        row, = (row for row in self.rows(at=now, pinned=()) if row.session_id == "session-1")
        self.assertEqual((row.state, row.prompt, row.model), ("working", "new task", "gpt-6.2-sol · High"))

    def test_turn_context_fills_missing_effort_after_prompt_hook(self):
        now = time.time()
        transcript = self.path.with_suffix(".jsonl")
        self.event("UserPromptSubmit", at=now, transcript_path=str(transcript),
                   thread_source="claude-pm", prompt="original preview")
        timestamp = datetime.fromtimestamp(now-1, timezone.utc).isoformat()
        transcript.write_text("".join(json.dumps({"type": kind, "timestamp": timestamp, "payload": body}) + "\n"
                                      for kind, body in [
                                          ("event_msg", {"type": "task_started", "turn_id": "turn-1"}),
                                          ("turn_context", {"turn_id": "turn-1", "model": "gpt-6.2", "effort": "medium"}),
                                      ]), encoding="utf-8")
        tracker = CodexSessionTracker()
        tracker.reconcile(self.path, self.data())
        row, = self.rows(at=now)
        self.assertEqual((row.model, row.prompt, row.state),
                         ("claude-pm · gpt-6.2 · Medium", "original preview", "working"))
        self.event("UserPromptSubmit", at=now+1, turn="turn-2", model="gpt-6.2-sol", thread_source="claude-pm")
        tracker.reconcile(self.path, self.data())
        self.assertEqual(self.rows(at=now+1)[0].model, "claude-pm · gpt-6.2-sol")

    def test_display_uses_registered_agents_and_their_own_reasoning_levels(self):
        now = time.time()
        self.event("UserPromptSubmit", sid="parent", at=now-3)
        self.event("UserPromptSubmit", sid="internal", at=now-2,
                   prompt="This is an app-generated request")
        root = self.path.parent
        db = sqlite3.connect(root / "state_5.sqlite")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE threads (
                id, agent_nickname, agent_path, model, reasoning_effort, cwd, rollout_path,
                created_at, updated_at, archived
            );
            CREATE TABLE thread_spawn_edges (parent_thread_id, child_thread_id, status);
        """)
        transcript = root / "agent.jsonl"
        timestamp = datetime.fromtimestamp(now-1, timezone.utc).isoformat()
        started = {"type": "event_msg", "timestamp": timestamp,
                   "payload": {"type": "task_started", "turn_id": "agent-turn"}}
        transcript.write_text(json.dumps(started) + "\n", encoding="utf-8")
        db.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?)",
                   ("agent", "Boyle", "/root/review_draft_hold", "gpt-6.2-astra", "high", r"C:\Work\Another",
                    str(transcript), now-2, now-1, 0))
        db.execute("INSERT INTO thread_spawn_edges VALUES (?,?,?)", ("parent", "agent", "open"))
        db.commit()

        tracker = CodexSubagentTracker(root)
        self.assertTrue(tracker.refresh(self.data(), ()))
        status = cs.summarize_codex_status(self.data(), now=now, subagents=tracker.entries)
        self.assertEqual([row.session_id for row in status.items], ["", "parent", "agent"])
        child = status.items[2]
        self.assertEqual((child.level, child.title, child.state, child.model),
                         (2, "Review draft hold", "working", "gpt-6.2-astra · High"))

        started["payload"]["type"] = "task_complete"
        with transcript.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(started) + "\n")
        tracker.next_check = 0
        self.assertTrue(tracker.refresh(self.data(), ()))
        status = cs.summarize_codex_status(self.data(), now=now, subagents=tracker.entries)
        self.assertEqual(status.items[2].state, "done")
        self.assertEqual(status.unread_done_count, 1)
        acknowledge_codex_status(self.path, session_id="agent", through=now - 2, subagents=tracker.entries)
        self.assertEqual(cs.summarize_codex_status(self.data(), now=now, subagents=tracker.entries).items[2].state,
                         "done")
        acknowledge_codex_status(self.path, session_id="agent", through=now, subagents=tracker.entries)
        status = cs.summarize_codex_status(self.data(), now=now, subagents=tracker.entries)
        self.assertEqual([row.session_id for row in status.items], ["", "parent"])
        status = cs.summarize_codex_status(self.data(), now=now, pinned=("agent",), subagents=tracker.entries)
        self.assertEqual([(row.session_id, row.level) for row in status.items],
                         [("", 0), ("parent", 1), ("agent", 2)])
        self.assertEqual(status.items[2].state, "idle")
        self.assertTrue(status.items[2].pinned)
        boundary = tracker.entries["agent"]["updated_at"] + SUBAGENT_COMPLETION_SECONDS
        visible = cs.summarize_codex_status(self.data(), now=boundary - 1, pinned=("agent",),
                                            subagents=tracker.entries)
        self.assertIn("agent", {row.session_id for row in visible.items})
        expired = cs.summarize_codex_status(self.data(), now=boundary, pinned=("agent",),
                                            subagents=tracker.entries)
        self.assertNotIn("agent", {row.session_id for row in expired.items})

        with transcript.open("a", encoding="utf-8") as stream:
            for event, offset in (("task_started", 1), ("turn_aborted", 2)):
                stream.write(json.dumps({
                    "type": "event_msg", "timestamp": datetime.fromtimestamp(now + offset, timezone.utc).isoformat(),
                    "payload": {"type": event, "turn_id": "agent-next-turn"},
                }) + "\n")
        tracker.next_check = 0
        self.assertTrue(tracker.refresh(self.data(), ()))
        status = cs.summarize_codex_status(self.data(), now=now + 2, subagents=tracker.entries)
        child = status.items[2]
        self.assertEqual((child.session_id, child.state, child.interrupted, status.unread_done_count),
                         ("agent", "idle", True, 0))
        child_entry = tracker.entries["agent"]
        boundary = child_entry["updated_at"] + SUBAGENT_COMPLETION_SECONDS
        descendant = dict(child_entry, state="working", interrupted=False, subagent_parent="agent")
        expired = cs.summarize_codex_status(self.data(), now=boundary, subagents={**tracker.entries, "descendant": descendant})
        self.assertEqual([(row.session_id, row.level) for row in expired.items if row.session_id],
                         [("parent", 1), ("descendant", 2)])

    def test_stale_turn_and_interrupt_do_not_mark_new_turn_complete(self):
        self.event("UserPromptSubmit", at=101)
        self.event("Stop", at=102, last_assistant_message="Previous reply.")
        self.event("UserPromptSubmit", at=104, turn="turn-2", prompt="current")
        self.event("Stop", at=105, last_assistant_message="Late previous reply.")
        self.event("Stop", at=105, turn="turn-2", agent_id="child", last_assistant_message="Child reply.")
        self.assertEqual((self.rows()[0].state, self.rows()[0].reply_preview), ("working", ""))
        self.event("Interrupt", at=106, turn="turn-2")
        self.event("Stop", at=107, turn="turn-2", last_assistant_message="Interrupted reply.")
        self.assertEqual((self.rows()[0].state, self.rows()[0].reply_preview), ("idle", ""))

    def test_old_turn_after_ack_cannot_restore_completion(self):
        self.event("UserPromptSubmit")
        self.event("UserPromptSubmit", turn="new")
        self.event("Stop", turn="new")
        acknowledge_codex_status(self.path, session_id="session-1", through=101)
        self.event("Stop")
        self.event("PermissionRequest")
        self.assertEqual(self.rows()[0].state, "idle")
        self.assertEqual(self.data()["sessions"]["session-1"]["turn_id"], "new")

    def test_overlapping_waits_resolve_independently_in_either_order(self):
        for first, second in (("a", "b"), ("b", "a")):
            self.event("UserPromptSubmit")
            for key in ("a", "b", "a"):
                self.event("PreToolUse", tool_name="request_user_input", tool_use_id=key)
            for key in ("unknown", first, first):
                self.event("PostToolUse", tool_name="request_user_input", tool_use_id=key)
                self.assertEqual(self.rows()[0].state, "waiting")
            self.event("PostToolUse", tool_name="request_user_input", tool_use_id=second)
            self.assertEqual(self.rows()[0].state, "working")

    def test_legacy_wait_survives_new_request(self):
        self.event("PermissionRequest", tool_name="Bash")
        data = self.data()
        entry = data["sessions"]["session-1"]
        entry.pop("pending_requests")
        entry.update(waiting_id="", waiting_tool="Bash")
        save_status_data(data, self.path)
        self.event("PreToolUse", tool_name="request_user_input", tool_use_id="q")
        self.event("PostToolUse", tool_name="request_user_input", tool_use_id="q")
        self.assertEqual(self.rows()[0].state, "working")
        self.event("PostToolUse", tool_name="Bash", tool_use_id="x")
        self.assertEqual(self.rows()[0].state, "working")

    def test_reasoning_effort_is_shown_in_english_for_the_reported_model(self):
        self.event("UserPromptSubmit", at=time.time())
        source = CodexThreadMetadata()
        source.refresh(lambda _: {"model": "gpt-6.2", "reasoningEffort": "xhigh"}, self.path)
        self.assertEqual(self.rows(at=time.time())[0].model, "gpt-6.2 · Extra High")

        # A response without the field leaves the last recorded value intact.
        source.refresh(lambda _: {"name": "Updated title"}, self.path)
        self.assertEqual(self.rows(at=time.time())[0].model, "gpt-6.2 · Extra High")

        self.event("UserPromptSubmit", at=time.time(), turn="next", model="gpt-6.2-sol")
        self.assertEqual(self.rows(at=time.time())[0].model, "gpt-6.2-sol")
        source.refresh(lambda _: {"model": "gpt-6.2-sol", "reasoningEffort": "high"}, self.path)
        self.assertEqual(self.rows(at=time.time())[0].model, "gpt-6.2-sol · High")
        source.refresh(lambda _: {"model": "gpt-6.2-sol", "reasoningEffort": None}, self.path)
        self.assertEqual(self.rows(at=time.time())[0].model, "gpt-6.2-sol")

    def test_claude_pm_source_marks_only_the_matching_session(self):
        transcript = self.path.with_suffix(".jsonl")
        header = {"type": "session_meta", "payload": {"id": "session-1", "thread_source": "claude-pm"}}
        transcript.write_text(json.dumps(header) + "\n", encoding="utf-8")
        with patch("monitor_app.codex_hook._cli_effort", return_value="medium"):
            self.event("UserPromptSubmit", transcript_path=str(transcript), prompt="assigned task")
        self.event("UserPromptSubmit", sid="other", transcript_path=str(transcript))
        rows = {row.session_id: row for row in self.rows(pinned=("session-1", "other"))}
        self.assertEqual(rows["session-1"].model, "claude-pm · gpt-6.2 · Medium")
        self.assertEqual(rows["session-1"].prompt, "assigned task")
        self.assertEqual(rows["other"].model, "gpt-6.2")

    def test_thread_workspace_replaces_the_hooks_initial_directory(self):
        now = time.time()
        self.event("UserPromptSubmit", at=now, cwd=r"C:\Temp\gpt-session-status")
        self.event("UserPromptSubmit", at=now, sid="another", cwd=r"C:\Work\Other")
        metadata = CodexThreadMetadata()
        metadata.refresh(lambda sid: {"name": "Actual title", "cwd": r"C:\Work\Project"}
                         if sid == "session-1" else {}, self.path)
        rows = self.rows(at=now, pinned=(), include_folders=True)
        self.assertIn("Project", [row.title for row in rows if row.state == "folder"])
        self.assertNotIn("gpt-session-status", [row.title for row in rows])
        self.event("PostToolUse", at=now + 35, cwd=r"C:\Temp\gpt-session-status")
        self.assertEqual(self.data()["sessions"]["session-1"]["cwd"], r"C:\Work\Project")

    def test_forks_remain_separate_sessions_in_their_own_folders(self):
        now = time.time()
        self.event("SessionStart", sid="main", at=now)
        self.event("UserPromptSubmit", sid="child", at=now + 1, cwd=r"D:/Worktree")
        self.event("UserPromptSubmit", sid="grandchild", at=now + 2)
        source = CodexThreadMetadata()
        source.refresh(lambda sid: {"forkedFromId": {"child": "main", "grandchild": "child"}.get(sid)}, self.path)

        self.assertEqual(self.data()["sessions"]["child"]["forked_from"], "main")
        rows = self.rows(at=now + 2, pinned=("main",), include_folders=True)
        self.assertEqual([(row.session_id, row.level) for row in rows],
                         [("", 0), ("main", 1), ("grandchild", 1), ("", 0), ("child", 1)])
        self.assertEqual([row.title for row in rows if row.state == "folder"], ["Project", "Worktree"])
        self.assertFalse(any(row.is_parent for row in rows))

    def test_closing_turn_clears_approval_even_with_stale_sidebar_badge(self):
        for event, expected in (("Stop", "done"), ("Interrupt", "idle"), ("SessionEnd", "idle")):
            now = time.time()
            self.event("UserPromptSubmit", at=now, turn=event)
            self.event("PermissionRequest", at=now, turn=event, tool_name="Bash")
            CodexThreadMetadata().refresh(lambda _: {"name": "Approval fixture"}, self.path)

            def current_state():
                status = cs.summarize_codex_status(
                    self.data(), now=now + 1, pinned=("session-1",),
                    approval_titles=frozenset({"Approval fixture"}),
                )
                return next(row.state for row in status.items if row.session_id == "session-1")

            self.assertEqual(current_state(), "approval_required")
            self.event(event, at=now + 1, turn=event)
            self.assertEqual(current_state(), expected)
            acknowledge_codex_status(self.path, session_id="session-1", through=now + 1)
            self.assertEqual(current_state(), "idle")

    def test_metadata_timeout_does_not_discard_adjacent_results(self):
        from monitor_app.codex_app_server import CodexRequestTimeout

        for sid in ("a", "b", "c"):
            self.event("SessionStart", sid=sid, at=time.time())
        def lookup(sid):
            if sid == "b":
                raise CodexRequestTimeout("fixture timeout")
            return {"name": sid.upper()}
        CodexThreadMetadata().refresh(lookup, self.path)
        sessions = self.data()["sessions"]
        self.assertEqual([sessions[sid].get("name") for sid in "abc"], ["A", None, "C"])

    def test_broken_metadata_connection_keeps_updates_obtained_before_failure(self):
        from monitor_app.codex_app_server import CodexConnectionError

        now = time.time()
        for sid in ("a", "b", "c"):
            self.event("SessionStart", sid=sid, at=now)

        lookup = Mock(side_effect=({"name": "A"}, CodexConnectionError("fixture broken pipe")))
        with self.assertRaises(CodexConnectionError):
            CodexThreadMetadata().refresh(lookup, self.path)
        sessions = self.data()["sessions"]
        self.assertEqual([sessions[sid].get("name") for sid in "abc"], ["A", None, None])
        self.assertEqual([call.args[0] for call in lookup.call_args_list], ["a", "b"])

    def test_stale_metadata_never_replaces_a_new_same_model_turns_effort(self):
        now = time.time()
        self.event("UserPromptSubmit", at=now - 1, turn="old")

        def delayed_old_metadata(_sid):
            with patch("monitor_app.codex_hook._cli_effort", return_value="high"):
                self.event("UserPromptSubmit", at=now, turn="new")
            return {"model": "gpt-6.2", "reasoningEffort": "low", "name": "Updated title"}

        CodexThreadMetadata().refresh(delayed_old_metadata, self.path)
        row, = self.rows(at=now)
        self.assertEqual((row.title, row.model), ("Updated title", "gpt-6.2 · High"))
        entry = self.data()["sessions"]["session-1"]
        self.assertEqual(entry["turn_id"], "new")
        self.assertNotEqual(entry.get("reasoning_effort"), "low")

    def test_input_tool_waits_and_returns_to_work(self):
        self.event("UserPromptSubmit")
        self.event("PreToolUse", at=101, tool_name="Bash")
        self.assertEqual(self.rows()[0].state, "working")
        self.event("PreToolUse", at=102, tool_name="request_user_input")
        self.assertEqual(self.rows()[0].state, "waiting")
        self.event("PostToolUse", at=103, tool_name="request_user_input")
        self.assertEqual(self.rows()[0].state, "working")

    def test_self_probe_subagents_and_unknown_events_are_ignored(self):
        with patch.dict(os.environ, {PROBE_ENV: "1"}):
            self.event("UserPromptSubmit")
        self.event("UserPromptSubmit", agent_id="child")
        self.event("Stop", sid="")
        self.event("unknown")
        self.assertFalse(self.path.exists())

    def test_invalid_file_cannot_be_overwritten_by_hook_or_ack(self):
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(StatusReadError):
            read_codex_data(self.path)
        with self.assertRaises(StatusReadError):
            self.event("Stop")
        with self.assertRaises(StatusReadError):
            acknowledge_codex_status(self.path, session_id="session-1", through=100)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")
        self.path.write_text('{"sessions": []}', encoding="utf-8")
        with self.assertRaises(StatusReadError):
            read_codex_data(self.path)

    def test_metadata_preserves_pinned_archived_sessions_and_removes_deleted_ones(self):
        transcript = self.path.with_name("absent.jsonl")
        save_preferences(replace(load_preferences(self.path.with_name("settings.json")),
                                 gpt_pinned_sessions=("session-1",)), self.path.with_name("settings.json"))
        old = time.time() - SESSION_TTL - 100
        self.event("UserPromptSubmit", at=old, transcript_path=str(transcript))
        data = self.data()
        data["sessions"]["session-1"]["name"] = "[PM] 부모"
        save_status_data(data, self.path)
        self.event("SessionStart", at=time.time(), sid="other")
        self.assertIn("session-1", self.data()["sessions"])
        source = CodexThreadMetadata()
        source.refresh(lambda sid: {"id": sid, "name": "[PM] 보관된 부모"}, self.path)
        self.assertEqual(self.rows(at=time.time(), pinned=("session-1",))[0].title, "[PM] 보관된 부모")
        source.refresh(Mock(side_effect=UsageError("server unavailable")), self.path)
        self.assertEqual(self.rows(at=time.time(), pinned=("session-1",))[0].title, "[PM] 보관된 부모")
        self.assertEqual(self.rows(at=time.time(), pinned=()), ())
        source.refresh(lambda _sid: None, self.path)
        self.assertEqual(self.rows(at=time.time(), pinned=("session-1",)), ())


    def test_hides_codex_memory_jobs_without_hiding_normal_sessions_or_children(self):
        now = time.time()
        cwd = "C:/agent-data/memories"
        header = "## Memory Writing Agent: Phase…"
        base = {"state": "working", "updated_at": now, "cwd": cwd, "prompt": header}
        completed = {**base, "state": "done", "unread_done": True}
        sessions = {
            "memory": dict(base),
            "memory_done": completed,
            "normal": {**base, "transcript": "C:/record.jsonl"},
            "project": {**base, "cwd": "C:/project/memories"},
            "regular_prompt": {**base, "prompt": "Review these notes."},
            "cli_session": {**base, "thread_source": "claude-pm"},
        }
        child = {**base, "subagent_parent": "normal", "name": "Review worker"}
        data = {"sessions": sessions}
        with patch.dict(os.environ, {"CODEX_HOME": "C:/agent-data"}):
            status = cs.summarize_codex_status(data, now=now, pinned=("memory", "memory_done"),
                                               subagents={"child": child})
            self.assertEqual({row.session_id for row in status.items if row.session_id},
                             {"normal", "project", "regular_prompt", "cli_session", "child"})
            self.assertEqual(next(row.level for row in status.items if row.session_id == "child"), 2)
            self.assertEqual(status.unread_done_count, 0)
            self.assertEqual(cs.new_completion_ids(data, {"sessions": {}}, now - 1), ())


class CodexTreeTests(unittest.TestCase):
    @staticmethod
    def entry(name, started, *, updated=None, state="idle", cwd=r"C:\Work\Project"):
        return dict(name=name, started_at=started, updated_at=started if updated is None else updated,
                    state=state, cwd=cwd, unread_done=state == "done")

    def test_parent_rows_and_pins_keep_order_with_activity_and_expiry(self):
        sessions = {
            "late": self.entry("[PM] 두 번째", 3),
            "kid": self.entry("추가 구현", 5, updated=99, state="working", cwd=r"c:\work\PROJECT"),
            "first": self.entry("[PM] 첫 번째", 1),
            "pin": self.entry("검토", 4, updated=80, state="done"),
            "old": self.entry("오래된 작업", -SESSION_TTL, state="done"),
            "elsewhere": self.entry("테스트", 6, state="working", cwd=r"C:\Work\Elsewhere"),
        }
        pins = ("pin", "first", "old")
        def rows():
            result = cs.summarize_codex_status({"sessions": sessions}, now=100, pinned=pins)
            self.assertEqual(result.unread_done_count, 1)
            return [(row.session_id, row.title, row.level, row.pinned) for row in result.items]
        expected = [("", "Elsewhere", 0, False), ("elsewhere", "테스트", 1, False),
                    ("", "Project", 0, False), ("pin", "검토", 1, True), ("first", "[PM] 첫 번째", 1, True),
                    ("old", "오래된 작업", 1, True), ("kid", "추가 구현", 1, False)]
        self.assertEqual(rows(), expected)
        sessions["late"]["updated_at"] = -SESSION_TTL
        sessions["first"]["updated_at"] = -SESSION_TTL
        self.assertEqual(rows(), expected)
        sessions["kid"]["subagent_parent"] = "late"
        nested = rows()
        self.assertEqual(nested[-2:], [("late", "[PM] 두 번째", 1, False), ("kid", "추가 구현", 2, False)])

    def test_visible_approval_marks_only_its_unique_session(self):
        sessions = {
            "a": self.entry("명령 검증", 1, state="waiting"),
            "b": self.entry("자동 검토", 2, state="waiting"),
        }
        def states(*titles):
            rows = cs.summarize_codex_status({"sessions": sessions}, now=10, approval_titles=frozenset(titles)).items
            return {row.session_id: row.state for row in rows if row.session_id}

        self.assertEqual(states("명령 검증"), {"a": "approval_required", "b": "working"})
        self.assertEqual(states(), {"a": "working", "b": "working"})
        sessions["b"]["name"] = "명령 검증"
        self.assertEqual(states("명령 검증"), {"a": "working", "b": "working"})

    def test_independent_claude_pm_sessions_are_siblings_with_local_pins(self):
        sessions = {
            "child": self.entry("서브", 2, state="waiting"),
            "other": self.entry("다른 프로젝트", 3, state="working", cwd=r"C:/Elsewhere"),
            "main": self.entry("메인", 1, updated=5, state="working"),
            "old": self.entry("이전 대화", 0),
        }
        for session in sessions.values():
            session["thread_source"] = "claude-pm"
        sessions["child"].update(name="Project", prompt="Review the prompt engine")
        rows = cs.summarize_codex_status({"sessions": sessions}, now=10).items
        self.assertEqual([(row.session_id, row.level) for row in rows],
                         [("", 0), ("other", 1), ("", 0), ("main", 1), ("child", 1)])
        self.assertFalse(any(row.is_parent for row in rows))
        self.assertEqual(rows[-1].title, "Review the prompt engine")
        self.assertEqual(rows[-1].model, "claude-pm")
        rows = cs.summarize_codex_status({"sessions": sessions}, now=10, pinned=("child",)).items
        self.assertEqual([row.session_id for row in rows], ["", "other", "", "child", "main"])
        self.assertTrue(rows[3].pinned)
        self.assertEqual(rows[3].state, "working")

    def test_gpt_pins_round_trip_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text('{"pinned_sessions":["claude"],"ag_pinned_sessions":["ag"]}', encoding="utf-8")
            old = load_preferences(path)
            self.assertEqual(old.gpt_pinned_sessions, ())
            new = replace(old, gpt_pinned_sessions=("codex",))
            save_preferences(new, path)
            self.assertEqual(load_preferences(path), new)


if __name__ == "__main__":
    unittest.main()
