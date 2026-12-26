import io
import json
import sqlite3
from datetime import datetime, timezone
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from monitor_app import antigravity_hook
from monitor_app.monitor_preferences import Preferences, normalize_preferences
from monitor_app.status_store import StatusReadError


class AntigravityHookTests(unittest.TestCase):
    def test_pre_invocation_and_stop_lifecycle(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            antigravity_hook.record_hook_event(
                {
                    "conversationId": "conv-1",
                    "hookEventName": "PreInvocation",
                    "workspacePaths": ["C:/work/SampleProject"],
                    "modelName": "Gemini 4",
                    "lastUserInput": "테스트 작업 시작",
                },
                path=status_file,
                now=1000.0,
            )
            status = antigravity_hook.read_antigravity_status(status_file, now=1005.0)
            self.assertEqual(status.working_count, 1)
            self.assertEqual(status.unread_done_count, 0)
            self.assertEqual(status.latest_title, "SampleProject")
            self.assertEqual(status.latest_detail, "테스트 작업 시작\n(Gemini 4)")

            antigravity_hook.record_hook_event(
                {
                    "conversationId": "conv-1",
                    "hookEventName": "Stop",
                    "workspacePaths": ["C:/work/SampleProject"],
                    "terminationReason": "ERROR",
                    "error": "Upstream service unavailable",
                    "lastUserInput": "테스트 작업 시작",
                },
                path=status_file,
                now=1010.0,
            )
            status = antigravity_hook.read_antigravity_status(status_file, now=1015.0)
            self.assertEqual(status.working_count, 0)
            self.assertEqual(status.unread_done_count, 1)
            self.assertEqual(status.latest_title, "SampleProject")
            self.assertTrue(status.latest_error)
            self.assertEqual(status.last_completed_at, 1010.0)

    def test_stop_limit_reason_is_idle_only_when_the_invocation_has_ended(self):
        from monitor_app.session_display import compact_session_badge

        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "status.json"
            cases = (
                ("You've hit your weekly quota", "quota_exhausted"),
                ("Too Many Requests (429)", "rate_limited"),
                ("RESOURCE_EXHAUSTED (code 429)", ""),
            )
            for side, (error, expected) in enumerate(cases):
                with self.subTest(error=error):
                    base = {"conversationId": f"conv-{side}", "cwd": tmp, "lastUserInput": "Work"}
                    hook = antigravity_hook.record_hook_event
                    read = antigravity_hook.read_antigravity_status
                    hook({**base, "hookEventName": "PreInvocation"}, path=status_file, now=1000)
                    hook({**base, "hookEventName": "Stop", "terminationReason": "ERROR",
                          "error": error, "fullyIdle": False}, path=status_file, now=1001)
                    self.assertEqual(read(status_file, now=1001).working_count, 1)
                    hook({**base, "hookEventName": "Stop", "terminationReason": "ERROR",
                          "error": error, "fullyIdle": True}, path=status_file, now=1002)
                    status = read(status_file, now=1003)
                    self.assertEqual((status.working_count, status.waiting_count, status.unread_done_count), (0, 0, 0))
                    rows = [row for row in status.items if row.session_id == base["conversationId"]]
                    self.assertEqual([(row.state, row.idle_reason) for row in rows],
                                     [("idle", expected)] if expected else [])
                    if not expected:
                        self.assertEqual(compact_session_badge(status.items, {"muted": "#888888"}, "en")[1], "Idle")
                    hook({**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL",
                          "fullyIdle": True}, path=status_file, now=1003)
                    self.assertEqual(read(status_file, now=1003).unread_done_count, 0)
                    hook({**base, "hookEventName": "PreInvocation"}, path=status_file, now=1004)
                    row, = (item for item in read(status_file, now=1004).items if item.session_id == base["conversationId"])
                    self.assertEqual((row.state, row.idle_reason), ("working", ""))
                    hook({**base, "hookEventName": "Stop", "terminationReason": "USER_CANCELED",
                          "error": error, "fullyIdle": True}, path=status_file, now=1005)

    def test_keeps_first_public_progress_and_resets_when_an_identical_prompt_starts_again(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            transcript = root / "transcript.jsonl"
            status_path = root / "status.json"
            prompt = "Review this report."
            base = {"conversationId": "progress", "cwd": str(root), "lastUserInput": prompt,
                    "transcriptPath": str(transcript)}
            events = []

            def hook(event, **fields):
                events.append(event)
                return antigravity_hook.record_hook_event(
                    {**base, "hookEventName": event, **fields}, path=status_path, now=1000 + len(events),
                )["sessions"]["progress"]

            def add(index, content="", *, source="MODEL", step_type="PLANNER_RESPONSE", **fields):
                with transcript.open("a", encoding="utf-8") as stream:
                    record = {"step_index": index, "type": step_type, "source": source, "status": "DONE",
                              "content": content, **fields}
                    stream.write(json.dumps(record) + "\n")

            add(1, prompt, source="USER_EXPLICIT", step_type="USER_INPUT")
            started = hook("PreInvocation", invocationNum=0, initialNumSteps=2)
            self.assertEqual(started.get("turn_input_step"), 1)
            self.assertNotIn("start_preview", started)
            add(2, thinking="Hidden reasoning.")
            add(3, tool_calls=[{"name": "read_file", "args": {"query": "Tool-only text."}}])
            self.assertNotIn("start_preview", hook("PostToolUse"))
            add(4, "I will check the report. More detail on my approach.",
                tool_calls=[{"name": "read_file", "args": {"query": "Private tool text."}}])
            add(5, "This later progress must not replace the first.")
            self.assertEqual(hook("PreToolUse")["start_preview"], "I will check the report.")
            followup = hook("PreInvocation", invocationNum=1, initialNumSteps=6)
            self.assertEqual((followup["start_preview"], followup["reply_step_floor"]),
                             ("I will check the report.", 6))
            add(6, "The report is ready. All checks passed.")
            first_done = hook("Stop", terminationReason="NO_TOOL_CALL", fullyIdle=True)
            self.assertEqual(first_done["reply_preview"], "The report is ready. All checks passed.")

            add(7, prompt, source="USER_EXPLICIT", step_type="USER_INPUT")
            second = hook("PreInvocation", invocationNum=0, initialNumSteps=8)
            self.assertEqual((second["state"], second["turn_input_step"]), ("working", 7))
            self.assertNotIn("start_preview", second)
            self.assertNotIn("reply_preview", second)
            late = hook("Stop", lastUserInput="Different earlier request.",
                        terminationReason="NO_TOOL_CALL", fullyIdle=True)
            self.assertEqual((late["state"], late["turn_input_step"]), ("working", 7))
            self.assertNotIn("reply_preview", late)
            add(8, "I will review it again. Details will follow.")
            resumed = hook("PreInvocation", invocationNum=1, initialNumSteps=9)
            self.assertEqual(resumed["start_preview"], "I will review it again.")
            row = next(row for row in antigravity_hook.read_antigravity_status(status_path, now=1010).items
                       if row.session_id == "progress")
            self.assertEqual((row.state, row.start_preview), ("working", "I will review it again."))
            add(9, "The updated report is ready.")
            second_done = hook("Stop", terminationReason="NO_TOOL_CALL", fullyIdle=True)
            self.assertEqual(second_done["reply_preview"], "The updated report is ready.")

            # Antigravity can restart its invocation counter for an internal follow-up.
            add(10, "Internal status.", source="SYSTEM", step_type="SYSTEM_MESSAGE")
            continued = hook("PreInvocation", invocationNum=0, initialNumSteps=10,
                             lastUserInput="Changed hook metadata.")
            self.assertEqual((continued["start_step_floor"], continued["turn_input_step"],
                              continued["start_preview"]), (8, 7, "I will review it again."))
            self.assertNotIn("reply_preview", continued)
            add(11, "Internal follow-up progress.")
            self.assertEqual(hook("PostToolUse")["start_preview"], "I will review it again.")

            # A real new invocation can precede flushing its user-input transcript line.
            third = hook("PreInvocation", invocationNum=0, initialNumSteps=13)
            self.assertEqual(third["start_preview"], "I will review it again.")
            add(12, prompt, source="USER_EXPLICIT", step_type="USER_INPUT")
            third = hook("PreToolUse")
            self.assertEqual(third["turn_input_step"], 12)
            self.assertNotIn("start_preview", third)
            add(13, "I will check once more. Details later.")
            third = hook("PostToolUse")
            self.assertEqual((third["turn_input_step"], third["start_preview"]),
                             (12, "I will check once more."))

    def test_final_reply_uses_latest_completed_model_step(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            status_path = root / "status.json"
            transcript = root / "transcript.jsonl"
            rows = [
                {"type": "PLANNER_RESPONSE", "step_index": 4, "source": "MODEL",
                 "status": "DONE", "content": "Old reply."},
                {"type": "USER_INPUT", "step_index": 5, "content": "Requested change."},
                {"type": "PLANNER_RESPONSE", "step_index": 6, "source": "MODEL", "status": "DONE",
                 "content": "Tool preamble.", "tool_calls": [{"name": "read_file"}]},
                {"type": "TOOL_RESULT", "step_index": 7, "content": "Tool output."},
                {"type": "PLANNER_RESPONSE", "step_index": 8, "source": "MODEL", "status": "DONE",
                 "content": "The change works.\nHere are the details.", "thinking": "Private analysis."},
            ]
            transcript.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            base = {"conversationId": "preview", "cwd": str(root), "lastUserInput": "Requested change.",
                    "transcriptPath": str(transcript)}
            antigravity_hook.record_hook_event(
                {**base, "hookEventName": "PreInvocation", "initialNumSteps": 8}, path=status_path, now=1000,
            )
            antigravity_hook.record_hook_event(
                {**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True},
                path=status_path, now=1001,
            )
            status = antigravity_hook.read_antigravity_status(status_path, now=1002)
            row = next(row for row in status.items if row.session_id == "preview")
            self.assertEqual(row.prompt, "Requested change.")
            self.assertEqual(row.reply_preview, "The change works. Here are the details.")
            self.assertEqual(status.latest_detail, row.reply_preview)

            antigravity_hook.record_hook_event(
                {**base, "hookEventName": "PreInvocation", "initialNumSteps": 10}, path=status_path, now=1003,
            )
            active = antigravity_hook.read_antigravity_status(status_path, now=1004)
            self.assertEqual(next(row for row in active.items if row.session_id == "preview").reply_preview, "")
            antigravity_hook.record_hook_event(
                {**base, "hookEventName": "Stop", "terminationReason": "model_stop", "fullyIdle": True},
                path=status_path, now=1005,
            )
            done = antigravity_hook.read_antigravity_status(status_path, now=1006)
            self.assertEqual(next(row for row in done.items if row.session_id == "preview").reply_preview, "")

    def test_only_normal_stop_reads_a_reply_and_retries_one_partial_flush(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            status_path = root / "status.json"
            transcript = root / "transcript.jsonl"
            final = json.dumps({"type": "PLANNER_RESPONSE", "step_index": 8, "source": "MODEL",
                                "status": "DONE", "content": "The finalized answer."}) + "\n"
            transcript.write_text(final[:-6], encoding="utf-8")
            base = {"conversationId": "flush", "cwd": str(root), "lastUserInput": "A request.",
                    "transcriptPath": str(transcript)}
            for reason, idle in (("USER_CANCELED", True), ("ERROR", True), ("MAX_INVOCATIONS", True),
                                 ("NO_TOOL_CALL", False)):
                antigravity_hook.record_hook_event(
                    {**base, "hookEventName": "PreInvocation", "initialNumSteps": 8}, path=status_path, now=1000,
                )
                with patch("monitor_app.antigravity_reply.time.sleep") as retry:
                    state = antigravity_hook.record_hook_event(
                        {**base, "hookEventName": "Stop", "terminationReason": reason, "fullyIdle": idle},
                        path=status_path, now=1001,
                    )
                retry.assert_not_called()
                self.assertNotIn("reply_preview", state["sessions"]["flush"])

            with patch("monitor_app.antigravity_reply.time.sleep",
                       side_effect=lambda _: transcript.write_text(final, encoding="utf-8")) as retry:
                state = antigravity_hook.record_hook_event(
                    {**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True},
                    path=status_path, now=1003,
                )
            retry.assert_called_once()
            self.assertEqual(state["sessions"]["flush"]["reply_preview"], "The finalized answer.")

    def test_late_limit_stop_cannot_end_a_new_invocation_with_the_same_text(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            transcript = root / "transcript.jsonl"
            status_file = root / "status.json"
            steps = [{"type": "USER_INPUT", "source": "USER_EXPLICIT", "step_index": 0},
                     {"type": "ERROR_MESSAGE", "step_index": 1},
                     {"type": "USER_INPUT", "source": "USER_EXPLICIT", "step_index": 2}]
            transcript.write_text("".join(json.dumps(step) + "\n" for step in steps), encoding="utf-8")
            base = {"conversationId": "conv", "cwd": tmp, "lastUserInput": "Same input",
                    "transcriptPath": str(transcript)}
            hook = antigravity_hook.record_hook_event
            hook({**base, "hookEventName": "PreInvocation", "initialNumSteps": 3}, path=status_file, now=1000)
            result = hook({**base, "hookEventName": "Stop", "terminationReason": "ERROR", "fullyIdle": True,
                           "error": "You've hit your weekly limit"}, path=status_file, now=1001)
            self.assertEqual(result["sessions"]["conv"]["state"], "working")
            self.assertNotIn("idle_reason", result["sessions"]["conv"])

    def test_reply_retry_leaves_a_new_invocation_working(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            status_path = root / "status.json"
            transcript = root / "transcript.jsonl"
            base = {"conversationId": "race", "cwd": str(root), "transcriptPath": str(transcript)}
            begin = {**base, "hookEventName": "PreInvocation", "initialNumSteps": 8}
            antigravity_hook.record_hook_event(begin, path=status_path, now=1000)

            def next_invocation(_delay):
                antigravity_hook.record_hook_event(
                    {**begin, "initialNumSteps": 10}, path=status_path, now=1002,
                )
                row = {"type": "PLANNER_RESPONSE", "step_index": 8, "source": "MODEL",
                       "status": "DONE", "content": "First reply."}
                transcript.write_text(json.dumps(row) + "\n", encoding="utf-8")

            with patch("monitor_app.antigravity_reply.time.sleep", side_effect=next_invocation):
                state = antigravity_hook.record_hook_event(
                    {**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True},
                    path=status_path, now=1001,
                )
            self.assertEqual(state["sessions"]["race"]["state"], "working")
            self.assertNotIn("reply_preview", state["sessions"]["race"])

    def test_duplicate_stop_preserves_acknowledged_final_reply(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            status_path = root / "status.json"
            transcript = root / "transcript.jsonl"
            reply = "First and final reply."
            row = {"type": "PLANNER_RESPONSE", "step_index": 8, "source": "MODEL",
                   "status": "DONE", "content": reply}
            transcript.write_text(json.dumps(row) + "\n", encoding="utf-8")
            base = {"conversationId": "duplicate", "cwd": str(root), "transcriptPath": str(transcript)}
            antigravity_hook.record_hook_event(
                {**base, "hookEventName": "PreInvocation", "initialNumSteps": 8}, path=status_path, now=1000,
            )
            stop = {**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True}
            read_reply = antigravity_hook.read_final_reply

            def complete_once_while_reading(*args):
                with patch.object(antigravity_hook, "read_final_reply", read_reply):
                    antigravity_hook.record_hook_event(stop, path=status_path, now=1001)
                antigravity_hook.acknowledge_antigravity_status(
                    status_path, session_id="duplicate", through=1001, now=1001,
                )
                return read_reply(*args)

            with patch.object(antigravity_hook, "read_final_reply", side_effect=complete_once_while_reading):
                antigravity_hook.record_hook_event(stop, path=status_path, now=1002)
            data = antigravity_hook.record_hook_event(stop, path=status_path, now=1003)
            completed = data["sessions"]["duplicate"]
            self.assertEqual(completed["reply_preview"], reply)
            self.assertFalse(completed["unread_done"])
            self.assertEqual(completed["updated_at"], 1001)
            self.assertEqual(data["last_completed_at"], 1001)

    def test_final_reply_does_not_use_tool_preamble_or_thoughts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            status_path = root / "status.json"
            transcript = root / "transcript.jsonl"
            rows = [
                {"type": "PLANNER_RESPONSE", "step_index": 8, "source": "MODEL", "status": "DONE",
                 "content": "Preliminary text."},
                {"type": "PLANNER_RESPONSE", "step_index": 9, "source": "MODEL", "status": "DONE",
                 "content": "Tool preamble.", "thinking": "Private analysis.", "tool_calls": [{"name": "read_file"}]},
                {"type": "TOOL_RESULT", "step_index": 10, "content": "Tool output."},
            ]
            transcript.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            base = {"conversationId": "tool", "cwd": str(root), "lastUserInput": "Requested change.",
                    "transcriptPath": str(transcript)}
            antigravity_hook.record_hook_event(
                {**base, "hookEventName": "PreInvocation", "initialNumSteps": 8}, path=status_path, now=1000,
            )
            with patch("monitor_app.antigravity_reply.time.sleep") as retry:
                state = antigravity_hook.record_hook_event(
                    {**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True},
                    path=status_path, now=1001,
                )
            retry.assert_called_once()
            self.assertNotIn("reply_preview", state["sessions"]["tool"])

    def test_acknowledge_clears_unread_done_without_touching_working(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            antigravity_hook.record_hook_event(
                {"conversationId": "conv-1", "hookEventName": "Stop", "cwd": "C:/work/Alpha"},
                path=status_file,
                now=2000.0,
            )
            antigravity_hook.record_hook_event(
                {"conversationId": "conv-2", "hookEventName": "PreInvocation", "cwd": "C:/work/Beta"},
                path=status_file,
                now=2005.0,
            )
            other = {"conversationId": "conv-3", "hookEventName": "Stop", "cwd": "C:/work/Alpha"}
            antigravity_hook.record_hook_event(other, path=status_file, now=2000)
            before = antigravity_hook.read_antigravity_status(status_file, now=2010.0)
            self.assertEqual((before.working_count, before.unread_done_count), (1, 2))

            after = antigravity_hook.acknowledge_antigravity_status(status_file, session_id="conv-1",
                                                                  through=2000, now=2015.0)
            self.assertEqual((after.working_count, after.unread_done_count), (1, 1))
            self.assertEqual(after.latest_title, "Beta")
            self.assertEqual([r.session_id for r in after.items if r.state == "done"], ["conv-3"])
            other["conversationId"] = "conv-1"
            antigravity_hook.record_hook_event(dict(other, hookEventName="PreInvocation"), path=status_file, now=2020)
            antigravity_hook.record_hook_event(other, path=status_file, now=2021)
            antigravity_hook.acknowledge_antigravity_status(status_file, session_id="conv-1", through=2000, now=2022)
            self.assertEqual(antigravity_hook.read_antigravity_status(status_file, now=2022).unread_done_count, 2)

    def test_stale_working_session_is_ignored(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            antigravity_hook.record_hook_event(
                {"conversationId": "conv-old", "hookEventName": "PreInvocation"},
                path=status_file,
                now=1000.0,
            )
            status = antigravity_hook.read_antigravity_status(
                status_file,
                now=1000.0 + antigravity_hook.WORKING_STALE_SECONDS + 10,
            )
            self.assertEqual(status.working_count, 0)

    def test_cli_main_always_outputs_json_even_on_bad_stdin(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            with (
                patch("monitor_app.antigravity_hook.antigravity_status_path", return_value=status_file),
                patch("sys.stdin", io.StringIO("not-json")),
                patch("sys.stdout", new_callable=io.StringIO) as out,
            ):
                code = antigravity_hook.main()
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue()), {})
            self.assertTrue((Path(tmp) / "hook-error.log").is_file())

    def test_hook_error_log_omits_prompt_and_keeps_default_permission_policy(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            secret = "synthetic-content"
            data = json.dumps({"lastUserInput": secret, "hookEventName": "PreToolUse"})
            with (
                patch("monitor_app.antigravity_hook.antigravity_status_path", return_value=status_file),
                patch("monitor_app.antigravity_hook.record_hook_event", side_effect=OSError(secret)),
                patch("sys.stdin", io.StringIO(data)),
                patch("sys.stdout", new_callable=io.StringIO) as out,
            ):
                self.assertEqual(antigravity_hook.main(), 0)
            self.assertEqual(json.loads(out.getvalue()), {"decision": "allow"})
            log = (Path(tmp) / "hook-error.log").read_text(encoding="utf-8")
            self.assertIn("OSError", log)
            self.assertNotIn(secret, log)

    def test_hook_log_write_failure_reports_to_stderr_and_keeps_default_response(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            secret = "synthetic-content"
            (Path(tmp) / "hook-error.log").mkdir()
            payload = json.dumps({"lastUserInput": secret, "hookEventName": "PreToolUse"})
            closed_stderr = io.StringIO()
            closed_stderr.close()

            for stderr in (io.StringIO(), None, closed_stderr):
                stdout = io.StringIO()
                with (
                    self.subTest(stderr=stderr),
                    patch("monitor_app.antigravity_hook.antigravity_status_path", return_value=status_file),
                    patch("monitor_app.antigravity_hook.record_hook_event", side_effect=RuntimeError(secret)),
                    patch("sys.stdin", io.StringIO(payload)),
                    patch("sys.stdout", stdout),
                    patch("sys.stderr", stderr),
                ):
                    self.assertEqual(antigravity_hook.main(), 0)
                self.assertEqual(stdout.getvalue(), '{"decision": "allow"}\n')
                if stderr is not None and not stderr.closed:
                    self.assertRegex(stderr.getvalue(),
                                     r"ANTIGRAVITY_HOOK_LOG_WRITE_FAILED (PermissionError|IsADirectoryError) hook_error=RuntimeError")
                    self.assertNotIn(secret, stderr.getvalue())

    def test_user_canceled_stop_does_not_trigger_completion(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            antigravity_hook.record_hook_event(
                {"conversationId": "conv-cancel", "hookEventName": "PreInvocation"},
                path=status_file,
                now=1000.0,
            )
            antigravity_hook.record_hook_event(
                {
                    "conversationId": "conv-cancel",
                    "hookEventName": "Stop",
                    "terminationReason": "USER_CANCELED",
                },
                path=status_file,
                now=1010.0,
            )
            status = antigravity_hook.read_antigravity_status(status_file, now=1015.0)
            self.assertEqual(status.working_count, 0)
            self.assertEqual(status.unread_done_count, 0)
            self.assertEqual(status.last_completed_at, 0.0)

    def test_recovers_missed_stop_only_from_newer_fully_idle_summary(self):
        with TemporaryDirectory() as tmp:
            db_file = Path(tmp) / "conversation_summaries.db"
            status_file = Path(tmp) / "antigravity-status.json"

            def summary_time(seconds: float) -> str:
                # Match Antigravity's seven-digit fractional timestamps on Windows.
                return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f9+00:00")

            with closing(sqlite3.connect(db_file)) as conn:
                conn.execute("""CREATE TABLE conversation_summaries (
                    conversation_id TEXT PRIMARY KEY, title TEXT, parent_conversation_id TEXT,
                    killed INTEGER, status TEXT, not_fully_idle INTEGER, last_modified_time TEXT)""")
                conn.executemany("INSERT INTO conversation_summaries VALUES (?, ?, '', 0, ?, ?, ?)", (
                    ("canceled", "Canceled", "CASCADE_RUN_STATUS_IDLE", 0, summary_time(1000)),
                    ("waiting", "Waiting", "CASCADE_RUN_STATUS_IDLE", 0, summary_time(1000)),
                    ("busy", "Busy", "CASCADE_RUN_STATUS_IDLE", 1, summary_time(1015)),
                    ("running", "Running", "CASCADE_RUN_STATUS_RUNNING", 0, summary_time(1015)),
                    ("invalid", "Invalid", "CASCADE_RUN_STATUS_IDLE", 0, "invalid timestamp"),
                ))
                conn.commit()
                for session in ("canceled", "waiting", "busy", "running", "invalid"):
                    payload = {"conversationId": session, "hookEventName": "PreInvocation"}
                    if session == "waiting":
                        payload.update(hookEventName="PreToolUse", toolCall={"name": "ask_question"})
                    antigravity_hook.record_hook_event(payload, path=status_file, db_path=db_file, now=1010.0)

                def read(now, pinned=()):
                    return antigravity_hook.read_antigravity_status(status_file, db_path=db_file, now=now, pinned=pinned)

                active = read(1012)
                self.assertEqual((active.working_count, active.waiting_count), (4, 1))
                saved = status_file.read_bytes()

                conn.execute("UPDATE conversation_summaries SET last_modified_time = ? WHERE conversation_id IN (?, ?)",
                             (summary_time(1015.5), "canceled", "waiting"))
                conn.commit()

                idle = read(1016, ("canceled", "waiting"))
                self.assertEqual((idle.working_count, idle.waiting_count, idle.unread_done_count), (3, 0, 0))
                self.assertEqual(idle.last_completed_at, 0.0)
                self.assertEqual({row.session_id: (row.state, row.updated_at) for row in idle.items if row.pinned},
                                 {"canceled": ("idle", 1015.5), "waiting": ("idle", 1015.5)})
                self.assertFalse({"canceled", "waiting"} & {row.session_id for row in read(1016).items})
                self.assertEqual(status_file.read_bytes(), saved)

                antigravity_hook.record_hook_event({"conversationId": "canceled", "hookEventName": "PreInvocation"},
                                                   path=status_file, db_path=db_file, now=1017.0)
                resumed = read(1018, ("canceled",))
                self.assertEqual(next(row.state for row in resumed.items if row.session_id == "canceled"), "working")

    def test_killed_session_is_excluded_from_status(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_file = root / "conversation_summaries.db"
            status_file = root / "antigravity-status.json"
            with closing(sqlite3.connect(db_file)) as conn:
                conn.execute(
                    "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, parent_conversation_id TEXT, killed INTEGER DEFAULT 0)"
                )
                conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)", ("s-alive", "Live", "", 0))
                conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)", ("s-dead", "Dead", "", 0))
                conn.commit()

            antigravity_hook.record_hook_event({"conversationId": "s-alive", "hookEventName": "PreInvocation"}, path=status_file, db_path=db_file, now=1000.0)
            antigravity_hook.record_hook_event({"conversationId": "s-dead", "hookEventName": "PreInvocation"}, path=status_file, db_path=db_file, now=1001.0)
            with closing(sqlite3.connect(db_file)) as conn:
                conn.execute("UPDATE conversation_summaries SET killed = 1 WHERE conversation_id = ?", ("s-dead",))
                conn.commit()

            status = antigravity_hook.read_antigravity_status(status_file, now=1002.0, db_path=db_file)
            self.assertEqual(status.working_count, 1)
            self.assertEqual([row.title for row in status.items if row.session_id], ["Live"])

    def test_concurrent_hook_writes_do_not_drop_sessions(self):
        import threading

        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            errors: list[Exception] = []

            def worker(idx: int) -> None:
                try:
                    antigravity_hook.record_hook_event(
                        {"conversationId": f"worker-{idx}", "hookEventName": "PreInvocation"},
                        path=status_file,
                        now=1000.0 + idx,
                    )
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            status = antigravity_hook.read_antigravity_status(status_file, now=1010.0)
            self.assertEqual(status.working_count, 6)

    def test_cli_and_app_read_parent_and_status_from_their_own_database(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            status_file = home / "antigravity-status.json"
            for folder, rows in (
                ("antigravity", (("app-parent", "App parent", "", 0), ("app-child", "App child", "app-parent", 0),
                                 ("cli-child", "Wrong duplicate", "app-parent", 1))),
                ("antigravity-cli", (("cli-parent", "CLI parent", "", 0), ("cli-child", "CLI child", "cli-parent", 0),
                                     ("app-child", "Wrong duplicate", "cli-parent", 1))),
            ):
                database = home / ".gemini" / folder / "conversation_summaries.db"
                database.parent.mkdir(parents=True)
                with closing(sqlite3.connect(database)) as conn:
                    conn.execute("CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, "
                                 "parent_conversation_id TEXT, killed INTEGER)")
                    conn.executemany("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)", rows)
                    conn.commit()

            with patch.object(Path, "home", return_value=home):
                records = (
                    ("app-parent", "antigravity"), ("app-child", "antigravity"),
                    ("cli-parent", "antigravity-cli"), ("cli-child", "antigravity-cli"),
                )
                for timestamp, (sid, provider) in enumerate(records, 1000):
                    transcript = home / ".gemini" / provider / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
                    antigravity_hook.record_hook_event(
                        {"conversationId": sid, "hookEventName": "PreInvocation",
                         "cwd": str(home / "Workspace"), "transcriptPath": str(transcript)},
                        path=status_file, now=timestamp,
                    )
                antigravity_hook.record_hook_event(
                    {"conversationId": "cli-child", "hookEventName": "PostToolUse"}, path=status_file, now=1004,
                )
                status = antigravity_hook.read_antigravity_status(status_file, now=1005)
                self.assertEqual([(row.session_id, row.level) for row in status.items if row.session_id],
                                 [("app-parent", 1), ("app-child", 2), ("cli-parent", 1), ("cli-child", 2)])
                data = antigravity_hook.load_status_data(status_file)
                self.assertEqual(data["sessions"]["cli-child"]["parent_id"], "cli-parent")
                self.assertEqual(data["sessions"]["app-child"]["parent_id"], "app-parent")

    def test_session_title_for_main_and_folder_for_subagent(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_file = root / "conversation_summaries.db"
            status_file = root / "antigravity-status.json"
            with closing(sqlite3.connect(db_file)) as conn:
                conn.execute(
                    "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, parent_conversation_id TEXT)"
                )
                conn.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
                    ("main-1", "화면 개발", ""),
                )
                conn.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?, ?)",
                    ("sub-1", "서브 내부 제목", "main-1"),
                )
                conn.commit()

            antigravity_hook.record_hook_event(
                {
                    "conversationId": "main-1",
                    "hookEventName": "PreInvocation",
                    "workspacePaths": ["C:/work/SampleProject"],
                },
                path=status_file,
                db_path=db_file,
                now=1000.0,
            )
            main_status = antigravity_hook.read_antigravity_status(status_file, now=1001.0)
            self.assertEqual(main_status.latest_title, "화면 개발")

            antigravity_hook.record_hook_event(
                {
                    "conversationId": "sub-1",
                    "hookEventName": "PreInvocation",
                    "workspacePaths": ["C:/work/SampleProject"],
                },
                path=status_file,
                db_path=db_file,
                now=1002.0,
            )
            sub_status = antigravity_hook.read_antigravity_status(status_file, now=1003.0)
            self.assertEqual(sub_status.latest_title, "SampleProject")
            folder, parent, child = sub_status.items
            self.assertEqual((folder.title, folder.level), ("SampleProject", 0))
            self.assertEqual((parent.title, parent.level, parent.is_parent), ("화면 개발", 1, True))
            self.assertEqual((child.title, child.level), ("SampleProject", 2))
            saved = antigravity_hook.load_status_data(status_file)
            self.assertEqual(saved["sessions"]["main-1"]["parent_id"], "")
            self.assertEqual(saved["sessions"]["sub-1"]["parent_id"], "main-1")

    def test_pm_session_only_nests_actual_subagents(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_file = root / "conversation_summaries.db"
            status_file = root / "antigravity-status.json"
            with closing(sqlite3.connect(db_file)) as conn:
                conn.execute(
                    "CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, parent_conversation_id TEXT)"
                )
                conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?)", ("pm-1", "[PM] Gemini Orchestrator", ""))
                conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?)", ("sub-1", "", "pm-1"))
                conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?)", ("other-1", "화면 개발", ""))
                conn.commit()

            for cid, event, ts in (
                ("pm-1", "PreInvocation", 1000.0),
                ("sub-1", "PreInvocation", 1001.0),
                ("other-1", "PreInvocation", 1002.0),
            ):
                antigravity_hook.record_hook_event(
                    {"conversationId": cid, "hookEventName": event, "workspacePaths": ["C:/work/SampleProject"]},
                    path=status_file,
                    db_path=db_file,
                    now=ts,
                )

            status = antigravity_hook.read_antigravity_status(status_file, now=1003.0)
            titles_levels = [(row.title, row.level, row.is_parent) for row in status.items]
            self.assertEqual(
                titles_levels,
                [
                    ("SampleProject", 0, False),
                    ("[PM] Gemini Orchestrator", 1, True),
                    ("SampleProject", 2, False),
                    ("화면 개발", 1, False),
                ],
            )

    def test_terminal_subagents_age_out_without_hiding_working_or_parent_rows(self):
        with TemporaryDirectory() as tmp:
            now = 4000
            sessions = {
                "parent": {"state": "done", "unread_done": True, "updated_at": now - 2000},
                "done": {"state": "done", "unread_done": True, "parent_id": "parent", "updated_at": now - 1800},
                "stopped": {"state": "idle", "termination_reason": "USER_CANCELED",
                            "parent_id": "parent", "updated_at": now - 1800},
                "working": {"state": "working", "parent_id": "parent", "updated_at": now - 2000},
            }
            data = {"sessions": sessions}
            options = {"pinned": ("done",), "db_path": Path(tmp) / "missing.db"}
            before = antigravity_hook.summarize_antigravity_status(data, now=now - 1, **options)
            self.assertEqual({row.session_id for row in before.items if row.session_id}, set(sessions))
            self.assertEqual(before.unread_done_count, 2)
            after = antigravity_hook.summarize_antigravity_status(data, now=now, **options)
            self.assertEqual({row.session_id: row.state for row in after.items if row.session_id},
                             {"parent": "done", "working": "working"})
            self.assertEqual(after.unread_done_count, 1)

    def test_pre_tool_use_waiting_and_post_tool_use_resumes_working(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            for tool_call in (
                {"name": "ask_question", "args": {}},
                {"name": "run_command", "args": {"BypassSandbox": True}},
            ):
                antigravity_hook.record_hook_event(
                    {
                        "conversationId": "conv-wait",
                        "hookEventName": "PreToolUse",
                        "toolCall": tool_call,
                    },
                    path=status_file,
                    now=1000.0,
                )
                waiting = antigravity_hook.read_antigravity_status(status_file, now=1001.0)
                self.assertEqual(waiting.waiting_count, 1)
                self.assertEqual(waiting.working_count, 0)
                self.assertEqual(next(row.state for row in waiting.items if row.session_id), "waiting")

            antigravity_hook.record_hook_event(
                {
                    "conversationId": "conv-wait",
                    "hookEventName": "PostToolUse",
                    "toolCall": {"name": "ask_question", "args": {}},
                },
                path=status_file,
                now=1002.0,
            )
            resumed = antigravity_hook.read_antigravity_status(status_file, now=1003.0)
            self.assertEqual(resumed.waiting_count, 0)
            self.assertEqual(resumed.working_count, 1)
            self.assertEqual(next(row.state for row in resumed.items if row.session_id), "working")

    def test_preferences_notify_sound_normalization(self):
        self.assertTrue(normalize_preferences({}).notify_sound)
        self.assertFalse(normalize_preferences({"notify_sound": False}).notify_sound)
        self.assertTrue(normalize_preferences({"notify_sound": "yes"}).notify_sound)
        self.assertTrue(Preferences().notify_sound)


class AntigravityReadFailureTests(unittest.TestCase):
    def test_unreadable_file_raises_and_is_not_overwritten(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "antigravity-status.json"
            antigravity_hook.record_hook_event({"conversationId": "a", "hookEventName": "PreInvocation"}, path=status_file, now=100)
            status_file.write_text("{ 쓰는 중", encoding="utf-8")
            with self.assertRaises(StatusReadError):
                antigravity_hook.read_antigravity_status(status_file, now=110)
            with self.assertRaises(StatusReadError):
                antigravity_hook.record_hook_event({"conversationId": "b", "hookEventName": "Stop"}, path=status_file, now=120)
            self.assertEqual(status_file.read_text(encoding="utf-8"), "{ 쓰는 중")


class AntigravityTreeTests(unittest.TestCase):
    def event(self, path, cid, name, workspace, now):
        antigravity_hook.record_hook_event(
            {"conversationId": cid, "hookEventName": name, "workspacePaths": [workspace]}, path=path, now=now)

    def rows(self, path, now, pinned=()):
        return [(r.state, r.title, r.level) for r in antigravity_hook.read_antigravity_status(path, now=now, pinned=pinned).items]

    def test_sessions_grouped_by_workspace_in_first_seen_order(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "antigravity-status.json"
            self.event(p, "a", "PreInvocation", "C:/work/Fox", 100)
            self.event(p, "b", "PreInvocation", "C:/work/Fox", 110)
            self.event(p, "a", "PreInvocation", "C:/work/Fox", 120)  # 활동해도 순서 유지
            self.assertEqual(self.rows(p, 130), [("folder", "Fox", 0), ("working", "Fox", 1), ("working", "Fox", 1)])
            self.assertEqual([r.session_id for r in antigravity_hook.read_antigravity_status(p, now=130).items][1:], ["a", "b"])

    def test_pinned_idle_session_stays_inside_its_folder(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "antigravity-status.json"
            self.event(p, "a", "Stop", "C:/work/Fox", 100)
            antigravity_hook.acknowledge_antigravity_status(p, session_id="a", through=100, now=101)
            self.event(p, "b", "PreInvocation", "C:/work/Other", 110)
            self.assertEqual(self.rows(p, 120, pinned=("a",)),
                             [("folder", "Fox", 0), ("idle", "Fox", 1), ("folder", "Other", 0), ("working", "Other", 1)])
            self.assertEqual(self.rows(p, 120), [("folder", "Other", 0), ("working", "Other", 1)])
            (p.parent / "settings.json").write_text('{"ag_pinned_sessions": ["a"]}', encoding="utf-8")
            next_day = 90_000
            self.event(p, "c", "PreInvocation", "C:/work/Other", next_day)
            self.assertEqual(self.rows(p, next_day, pinned=("a",)),
                             [("folder", "Fox", 0), ("idle", "Fox", 1), ("folder", "Other", 0), ("working", "Other", 1)])
