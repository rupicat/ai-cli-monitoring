import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from monitor_app import claude_status as cs
from monitor_app.claude_transcript import read_transcript_model
from monitor_app import claude_usage as cu
from monitor_app.cli_discovery import PROBE_ENV
from monitor_app.status_store import StatusReadError, save_status_data, status_file_lock


class ClaudeUsageTests(unittest.TestCase):
    def test_statusline_saves_and_formats_remaining(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-usage.json"
            payload = {"rate_limits": {
                "five_hour": {"used_percentage": 11, "resets_at": 2000},
                "seven_day": {"used_percentage": 46.4, "resets_at": 9000},
            }}
            self.assertTrue(cu.record_statusline(payload, path=target, now=1000))
            usage = cu.read_claude_usage(target)
            self.assertEqual(usage.saved_at, 1000)
            self.assertEqual(cu.format_usage_line(usage, now=1500), "5시간 89% · 1주 54% 남음")
            self.assertEqual(cu.lowest_remaining(usage, now=1500), 54)

    def test_window_past_reset_counts_as_full(self):
        usage = cu.ClaudeUsage(cu.ClaudeWindow(95, 2000), None, 1000)
        self.assertEqual(cu.format_usage_line(usage, now=2500), "5시간 100% 남음")

    def test_missing_rate_limits_keeps_previous_file(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-usage.json"
            cu.record_statusline({"rate_limits": {"seven_day": {"used_percentage": 40, "resets_at": 5}}}, path=target, now=1)
            self.assertFalse(cu.record_statusline({"model": {}}, path=target, now=2))
            usage = cu.read_claude_usage(target)
            self.assertIsNone(usage.five_hour)
            self.assertEqual(usage.seven_day.used, 40)
            self.assertEqual(usage.saved_at, 1)

    def test_no_file_gives_empty_line(self):
        with TemporaryDirectory() as tmp:
            usage = cu.read_claude_usage(Path(tmp) / "none.json")
        self.assertEqual(cu.format_usage_line(usage), "")
        self.assertEqual(cu.format_age(0), "")
        self.assertEqual(cu.format_age(100, now=100 + 3 * 60), "3분 전")


class ClaudeHookTests(unittest.TestCase):
    def event(self, target, name, now, **extra):
        payload = {"hook_event_name": name, "session_id": "s1", "cwd": "C:/work/SampleProject", **extra}
        cs.record_hook_event(payload, path=target, now=now)

    def test_fresh_cli_idle_state_clears_only_the_matching_working_session(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            runtime = Path(tmp) / "sessions"
            runtime.mkdir()
            self.event(target, "UserPromptSubmit", 100, session_id="idle")
            self.event(target, "UserPromptSubmit", 120, session_id="resumed")
            self.event(target, "UserPromptSubmit", 100, session_id="active")
            self.event(target, "UserPromptSubmit", 100, session_id="waiting")
            self.event(target, "Notification", 101, session_id="waiting", notification_type="permission_prompt")
            samples = (
                ("idle", "idle", 101),
                ("resumed", "idle", 110),
                ("active", "working", 110),
                ("active", "idle", 105),
                ("waiting", "idle", 102),
            )
            for number, (session_id, state, when) in enumerate(samples):
                data = {"sessionId": session_id, "status": state, "statusUpdatedAt": when * 1000}
                (runtime / f"{number}.json").write_text(json.dumps(data), encoding="utf-8")
            kwargs = {"now": 121, "live_sessions_dir": runtime, "pinned": ("idle",)}
            for status in (
                cs.read_claude_status(target, **kwargs),
                cs.acknowledge_claude_status(target, session_id=None, through=119, **kwargs),
            ):
                rows = {row.session_id: row.state for row in status.items if row.session_id}
                self.assertEqual(rows, {"idle": "idle", "resumed": "working",
                                        "active": "working", "waiting": "waiting"})
                self.assertEqual((status.working_count, status.unread_done_count), (2, 0))

    def test_stop_failure_records_only_confirmed_limit_reasons_and_clears_on_next_prompt(self):
        cases = (
            ("rate_limit", "You've hit your weekly limit", "quota_exhausted"),
            ("rate_limit", "429 Too Many Requests", "rate_limited"),
            ("server_error", "Quota error from an unrelated message", ""),
        )
        with TemporaryDirectory() as tmp:
            for index, (error, details, expected) in enumerate(cases):
                with self.subTest(error=error, details=details):
                    target = Path(tmp) / f"status-{index}.json"
                    self.event(target, "UserPromptSubmit", 100, prompt_id="first")
                    self.event(target, "StopFailure", 110, prompt_id="first",
                               error=error, last_assistant_message=details)
                    status = cs.read_claude_status(target, now=111)
                    self.assertEqual((status.working_count, status.waiting_count, status.unread_done_count), (0, 0, 0))
                    self.assertEqual([row.idle_reason for row in status.items if row.session_id],
                                     [expected] if expected else [])
                    self.event(target, "UserPromptSubmit", 120, prompt_id="next")
                    self.event(target, "StopFailure", 115, error="rate_limit")
                    row, = (row for row in cs.read_claude_status(target, now=121).items if row.session_id)
                    self.assertEqual((row.state, row.idle_reason), ("working", ""))

    def test_lifecycle_working_waiting_done_ack(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            self.event(target, "UserPromptSubmit", 100, prompt="hi")
            status = cs.read_claude_status(target, now=101)
            self.assertEqual((status.working_count, status.latest_title), (1, "SampleProject"))
            self.assertEqual([(i.state, i.prompt) for i in status.items if i.session_id], [("working", "hi")])

            self.event(target, "Notification", 110, notification_type="permission_prompt")
            status = cs.read_claude_status(target, now=111)
            self.assertEqual(status.waiting_count, 1)
            self.assertEqual([(i.state, i.prompt) for i in status.items if i.session_id], [("waiting", "hi")])

            self.event(target, "Notification", 115, notification_type="idle_prompt")
            self.assertEqual(cs.read_claude_status(target, now=116).waiting_count, 0)

            self.event(target, "PostToolUse", 120)
            self.event(target, "Stop", 130, last_assistant_message="First sentence.\nSecond sentence.")
            status = cs.read_claude_status(target, now=131)
            self.assertEqual((status.working_count, status.waiting_count, status.unread_done_count), (0, 0, 1))
            self.assertEqual(status.last_completed_at, 130)
            row, = (row for row in status.items if row.session_id)
            self.assertEqual((row.prompt, row.reply_preview), ("hi", "First sentence. Second sentence."))

            status = cs.acknowledge_claude_status(target, session_id="s1", through=130, now=140, pinned=("s1",))
            self.assertEqual(status.unread_done_count, 0)
            row, = (row for row in status.items if row.session_id)
            self.assertEqual((row.state, row.reply_preview), ("idle", "First sentence. Second sentence."))

    def test_acknowledge_one_of_two_completions_and_preserve_later_turn(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            for sid in ("a", "b"):
                self.event(target, "Stop", 100, session_id=sid, session_title="Same title")
            cs.acknowledge_claude_status(target, session_id="a", through=100, now=101)
            rows = cs.read_claude_status(target, pinned=("a",), now=101).items
            self.assertEqual({r.session_id: r.state for r in rows if r.session_id}, {"a": "idle", "b": "done"})
            self.event(target, "UserPromptSubmit", 102, session_id="a")
            self.event(target, "Stop", 103, session_id="a")
            cs.acknowledge_claude_status(target, session_id="a", through=100, now=104)
            self.assertEqual(cs.read_claude_status(target, now=104).unread_done_count, 2)

    def test_new_prompt_is_visible_before_claude_creates_its_transcript(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            transcript = Path(tmp) / "first-turn.jsonl"
            self.event(target, "UserPromptSubmit", 100, prompt="Show this", transcript_path=str(transcript))
            status = cs.read_claude_status(target, now=101)
            self.assertEqual([(row.state, row.prompt) for row in status.items if row.session_id], [("working", "Show this")])
            self.assertEqual(cs.read_claude_status(target, now=131).working_count, 0)

            transcript.touch()
            self.event(target, "PreToolUse", 132, transcript_path=str(transcript))
            self.assertEqual(cs.read_claude_status(target, now=133).working_count, 1)
            transcript.unlink()
            self.assertEqual(cs.read_claude_status(target, now=134).working_count, 0)

    def test_late_tool_event_does_not_reopen_completed_turn(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            self.event(target, "UserPromptSubmit", 100, prompt_id="first")
            self.event(target, "PostToolUse", 121, prompt_id="first", tool_use_id="read")
            self.event(target, "Stop", 120, prompt_id="first", last_assistant_message="First reply.")
            self.event(target, "PostToolUse", 122, prompt_id="first", tool_use_id="read")
            self.event(target, "PreToolUse", 123, tool_use_id="legacy")
            status = cs.read_claude_status(target, now=124)
            self.assertEqual((status.working_count, status.unread_done_count), (0, 1))
            self.event(target, "UserPromptSubmit", 125, prompt_id="second")
            self.event(target, "Stop", 126, prompt_id="first", last_assistant_message="Late previous reply.")
            status = cs.read_claude_status(target, now=127)
            self.assertEqual((status.working_count, status.unread_done_count), (1, 0))
            row, = (row for row in status.items if row.session_id)
            self.assertEqual(row.reply_preview, "")

    def test_approval_is_preserved_until_matching_tool_finishes(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            self.event(target, "UserPromptSubmit", 100, prompt_id="turn")
            self.event(target, "PreToolUse", 101, prompt_id="turn", tool_use_id="awaiting")
            self.event(target, "Notification", 110, notification_type="permission_prompt", prompt_id="turn")
            self.event(target, "PreToolUse", 111, prompt_id="turn", tool_use_id="late")
            self.event(target, "PostToolUse", 112, prompt_id="turn", tool_use_id="unrelated")
            self.event(target, "PostToolUse", 113)  # older hook payloads can have no identifiers
            self.assertEqual(cs.read_claude_status(target, now=114).waiting_count, 1)
            self.event(target, "PostToolUse", 115, prompt_id="turn", tool_use_id="awaiting")
            status = cs.read_claude_status(target, now=116)
            self.assertEqual((status.waiting_count, status.working_count), (0, 1))

    def test_approval_with_multiple_candidates_does_not_guess_which_tool_finished(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            for tool in ("a", "b"):
                self.event(target, "PreToolUse", 101, tool_use_id=tool)
            self.event(target, "Notification", 110, notification_type="permission_prompt")
            self.event(target, "PostToolUse", 111, tool_use_id="a")
            self.assertEqual(cs.read_claude_status(target, now=112).waiting_count, 1)
            self.event(target, "Stop", 113)
            self.assertEqual(cs.read_claude_status(target, now=114).unread_done_count, 1)

    def test_interrupted_tool_clears_only_the_current_approval(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            self.event(target, "UserPromptSubmit", 100, prompt_id="turn")
            self.event(target, "PreToolUse", 101, prompt_id="turn", tool_use_id="awaiting")
            self.event(target, "Notification", 110, prompt_id="turn", notification_type="permission_prompt")
            self.event(target, "PostToolUseFailure", 111, prompt_id="prior", tool_use_id="awaiting", is_interrupt=True)
            self.assertEqual(cs.read_claude_status(target, now=112).waiting_count, 1)
            self.event(target, "PostToolUseFailure", 113, prompt_id="turn", tool_use_id="awaiting", is_interrupt=True)
            status = cs.read_claude_status(target, now=114)
            self.assertEqual((status.working_count, status.waiting_count, status.unread_done_count), (0, 0, 0))

    def test_transcript_interrupt_retires_only_that_turn_without_a_completion(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            transcript = Path(tmp) / "s1.jsonl"
            request = {"type": "api-request", "params": {
                "model": "claude-opus-5-5", "output_config": {"effort": "medium"},
            }}
            stopped = {
                "type": "user", "rowSource": "harness", "timestamp": "1970-01-01T00:01:50Z",
                "sessionId": "s1", "promptId": "first", "message": {
                    "role": "user", "content": [{"type": "text", "text": "[Request interrupted by user]"}],
                },
            }
            transcript.write_text(json.dumps(request) + "\n", encoding="utf-8")
            self.event(target, "UserPromptSubmit", 100, prompt_id="first", transcript_path=str(transcript))
            self.event(target, "PreToolUse", 105, prompt_id="first")
            self.assertEqual(cs.read_claude_status(target, now=106).working_count, 1)

            with transcript.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({**stopped, "rowSource": "user"}) + "\n")
            self.assertEqual(cs.read_claude_status(target, now=111).working_count, 1)
            with transcript.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(stopped) + "\n")

            self.event(target, "PostToolUse", 112, prompt_id="first")
            status = cs.read_claude_status(target, now=113, pinned=("s1",))
            self.assertEqual((status.working_count, status.waiting_count, status.unread_done_count), (0, 0, 0))
            session, = (row for row in status.items if row.session_id)
            self.assertEqual((session.state, session.model, session.updated_at),
                             ("idle", "Opus 5.5 · Medium", 110))
            self.assertFalse(cs.read_claude_status(target, now=113).items)
            self.event(target, "Stop", 114, prompt_id="first", last_assistant_message="Interrupted reply.")
            status = cs.read_claude_status(target, now=115, pinned=("s1",))
            session, = (row for row in status.items if row.session_id)
            self.assertEqual((session.state, session.reply_preview), ("idle", ""))

            self.event(target, "UserPromptSubmit", 120, prompt_id="second")
            self.assertEqual(cs.read_claude_status(target, now=121).working_count, 1)

    def test_subagent_events_and_session_end(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            self.event(target, "UserPromptSubmit", 100)
            self.event(target, "Stop", 105, agent_id="sub-1", last_assistant_message="Child reply.")
            status = cs.read_claude_status(target, now=106)
            self.assertEqual(status.working_count, 1)
            row, = (row for row in status.items if row.session_id)
            self.assertEqual(row.reply_preview, "")
            self.event(target, "StopFailure", 107, last_assistant_message="Rendered API error.")
            self.event(target, "Stop", 108, last_assistant_message="Incomplete reply.")
            status = cs.read_claude_status(target, now=109, pinned=("s1",))
            row, = (row for row in status.items if row.session_id)
            self.assertEqual((row.state, row.reply_preview), ("idle", ""))
            self.event(target, "SessionEnd", 110, reason="other")
            status = cs.read_claude_status(target, now=111)
            self.assertEqual((status.working_count, status.unread_done_count), (0, 0))

    def test_stale_working_is_ignored(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            self.event(target, "PreToolUse", 100)
            status = cs.read_claude_status(target, now=100 + cs.WORKING_STALE_SECONDS + 1)
            self.assertEqual(status.working_count, 0)


class ClaudeConcurrentStateTests(unittest.TestCase):
    def test_busy_status_file_rejects_writer_without_overwriting_owner(self):

        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            first = {"hook_event_name": "UserPromptSubmit", "session_id": "existing"}
            cs.record_hook_event(first, path=target, now=100)
            original = target.read_bytes()

            def short_lock(path, *, timeout=0.5):
                return status_file_lock(path, timeout=0.04)
            with status_file_lock(target), patch.object(cs, "status_file_lock", short_lock):
                with self.assertRaises(OSError):
                    cs.record_hook_event({**first, "session_id": "new"}, path=target, now=101)
                self.assertEqual(target.read_bytes(), original)
            state = cs.record_hook_event({**first, "session_id": "new"}, path=target, now=102)
            self.assertEqual(set(state["sessions"]), {"existing", "new"})

    def test_simultaneous_statuslines_merge_session_metadata(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        first_read, second_started, second_read, release = (Event() for _ in range(4))
        load = cs.load_status_strict

        def controlled_load(path):
            data = load(path)
            if not first_read.is_set():
                first_read.set()
                if not release.wait(2):
                    raise TimeoutError("the first writer was not released")
            else:
                second_read.set()
            return data

        def second_writer(path):
            second_started.set()
            return cs.record_session_meta({"session_id": "second"}, path=path, now=101)

        with TemporaryDirectory() as tmp, ThreadPoolExecutor(max_workers=2) as executor:
            target = Path(tmp) / "claude-sessions.json"
            with patch.object(cs, "load_status_strict", side_effect=controlled_load):
                first = executor.submit(cs.record_session_meta, {"session_id": "first"}, path=target, now=100)
                try:
                    self.assertTrue(first_read.wait(2))
                    second = executor.submit(second_writer, target)
                    self.assertTrue(second_started.wait(2))
                    self.assertFalse(second_read.wait(0.15))
                finally:
                    release.set()
                self.assertTrue(first.result(timeout=2))
                self.assertTrue(second.result(timeout=2))
            self.assertEqual(set(load(target)["sessions"]), {"first", "second"})


class ClaudeCliTests(unittest.TestCase):
    def run_main(self, mode, stdin_text):
        stdin = io.TextIOWrapper(io.BytesIO(stdin_text.encode("utf-8")), encoding="utf-8")
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with patch("sys.stdin", stdin), patch("sys.stdout", out):
            code = cs.main([mode])
            out.flush()
            return code, out.buffer.getvalue().decode("utf-8")

    def test_hook_prints_nothing_even_on_bad_input(self):
        with TemporaryDirectory() as tmp, patch("monitor_app.app_storage.application_directory", return_value=Path(tmp)):
            code, text = self.run_main("hook", "not-json")
        self.assertEqual((code, text), (0, ""))

    def test_statusline_prints_line(self):
        payload = json.dumps({"rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": 4102444800}}})
        with TemporaryDirectory() as tmp, patch("monitor_app.claude_usage.data_directory", return_value=Path(tmp) / "data"):
            code, text = self.run_main("statusline", payload)
            self.assertTrue((Path(tmp) / "data" / "claude-usage.json").exists())
        self.assertEqual((code, text), (0, "5시간 80% 남음\n"))


    def test_statusline_keeps_the_other_write_and_output_when_one_write_fails(self):
        payload = json.dumps({
            "session_id": "s1",
            "model": {"display_name": "Opus"},
            "rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": 4102444800}},
        })
        for usage_fails in (True, False):
            module, function = (cu, "record_statusline") if usage_fails else (cs, "record_session_meta")
            with self.subTest(usage_fails=usage_fails), TemporaryDirectory() as tmp, \
                 patch("monitor_app.claude_usage.data_directory", return_value=Path(tmp) / "data"), \
                 patch("monitor_app.claude_status.data_directory", return_value=Path(tmp) / "data"), \
                 patch.object(module, function, side_effect=OSError("store unavailable")):
                self.assertEqual(self.run_main("statusline", payload), (0, "5시간 80% 남음\n"))
                self.assertEqual(cu.claude_usage_path().exists(), not usage_fails)
                self.assertEqual(cs.claude_sessions_path().exists(), usage_fails)


class ClaudeSessionMetaTests(unittest.TestCase):
    def test_statusline_meta_joins_into_items(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "claude-status.json"
            meta_file = Path(tmp) / "claude-sessions.json"
            cs.record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": "C:/work/Fox", "prompt": "질문"}, path=status_file, now=100)
            self.assertTrue(cs.record_session_meta({
                "session_id": "s1", "model": {"display_name": "Opus"},
                "context_window": {"used_percentage": 41.6}, "session_name": "사용량 앱",
            }, path=meta_file, now=101))
            self.assertFalse(cs.record_session_meta({
                "session_id": "s1", "model": {"display_name": "Opus"},
                "context_window": {"used_percentage": 41.6}, "session_name": "사용량 앱",
            }, path=meta_file, now=102))
            status = cs.read_claude_status(status_file, now=103)
            item, = (row for row in status.items if row.session_id)
            self.assertEqual((item.title, item.model, item.context_percent, item.prompt), ("사용량 앱", "Opus", 42, "질문"))
            self.assertEqual(status.latest_title, "사용량 앱")

    def test_hook_session_title_wins_over_folder(self):
        with TemporaryDirectory() as tmp:
            status_file = Path(tmp) / "claude-status.json"
            cs.record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": "C:/work/Fox", "session_title": "제목"}, path=status_file, now=100)
            cs.record_hook_event({"hook_event_name": "Stop", "session_id": "s1", "cwd": "C:/work/Fox"}, path=status_file, now=110)
            row, = (row for row in cs.read_claude_status(status_file, now=111).items if row.session_id)
            self.assertEqual(row.title, "제목")


class ClaudePromptCleanTests(unittest.TestCase):
    def test_system_reminder_blocks_are_removed(self):
        payload = {"prompt": "<system-reminder>\nLinked sessions now: x\n</system-reminder>\n완료 표시 고쳐줘"}
        self.assertEqual(cs._clean_prompt(payload), "완료 표시 고쳐줘")

    def test_only_tags_gives_empty_so_previous_prompt_is_kept(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-status.json"
            cs.record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": "원래 질문"}, path=target, now=100)
            cs.record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "s1",
                                  "prompt": "<side-sessions-event>done</side-sessions-event>"}, path=target, now=110)
            row, = (row for row in cs.read_claude_status(target, now=111).items if row.session_id)
            self.assertEqual(row.prompt, "원래 질문")


class ClaudeTreeTests(unittest.TestCase):
    def hook(self, target, sid, name, cwd, event="UserPromptSubmit", now=100):
        cs.record_hook_event({"hook_event_name": event, "session_id": sid, "cwd": cwd, "session_title": name}, path=target, now=now)

    def rows(self, target, now=200):
        return [(r.state, r.title, r.level) for r in cs.read_claude_status(target, now=now).items]

    def test_independent_sessions_share_the_folder_even_with_a_pm_title(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp) / "claude-status.json"
            self.hook(t, "p", "[PM] Sample Project 개발", "C:/work/Fox", event="Stop", now=90)
            cs.acknowledge_claude_status(t, session_id="p", through=90, now=95)  # 부모는 대기 상태
            self.hook(t, "c1", "그래프 수정", "C:/work/Fox", now=100)
            self.hook(t, "x", "다른 일", "C:/work/Other", now=110)
            self.hook(t, "y", "또 다른 일", "C:/work/Other", now=120)
            self.assertEqual(self.rows(t), [
                ("folder", "Fox", 0),
                ("working", "그래프 수정", 1),
                ("folder", "Other", 0),
                ("working", "다른 일", 1),
                ("working", "또 다른 일", 1),
            ])

    def test_activity_does_not_reorder_list(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp) / "claude-status.json"
            self.hook(t, "p", "[PM] 주력", "C:/work/Fox", now=100)
            self.hook(t, "c1", "첫째", "C:/work/Fox", now=110)
            self.hook(t, "c2", "둘째", "C:/work/Fox", now=120)
            self.hook(t, "o", "다른 폴더", "C:/work/Other", now=130)
            before = self.rows(t, now=140)
            self.hook(t, "o", "다른 폴더", "C:/work/Other", event="PostToolUse", now=150)
            self.hook(t, "c1", "첫째", "C:/work/Fox", event="Notification", now=160)
            self.assertEqual([r[1:] for r in self.rows(t, now=170)], [r[1:] for r in before])
            self.assertEqual(before[:2], [("folder", "Fox", 0), ("working", "[PM] 주력", 1)])

    def test_single_session_has_a_folder_header(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp) / "claude-status.json"
            self.hook(t, "a", "혼자", "C:/work/Solo")
            self.assertEqual(self.rows(t), [("folder", "Solo", 0), ("working", "혼자", 1)])

    def test_old_pins_survive_hook_updates_without_a_title_exception(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp) / "claude-status.json"
            t.with_name("settings.json").write_text('{"pinned_sessions":["p"]}', encoding="utf-8")
            self.hook(t, "p", "고정 세션", "C:/work/Fox", event="Stop", now=90)
            self.hook(t, "old", "[PM] 쉬는 중", "C:/work/Fox", event="Stop", now=90)
            cs.record_hook_event({"hook_event_name": "SessionEnd", "session_id": "p", "reason": "other"},
                                 path=t, now=100)
            late = 100 + 3 * 86400
            self.hook(t, "new", "새 작업", "C:/work/Fox", now=late)
            status = cs.read_claude_status(t, now=late, pinned=("p",))
            self.assertEqual([(r.session_id, r.state, r.pinned) for r in status.items if r.session_id],
                             [("p", "idle", True), ("new", "working", False)])
            self.assertNotIn("old", json.loads(t.read_text(encoding="utf-8"))["sessions"])

    def test_old_parent_is_visible_only_as_context_for_a_current_child(self):
        late = 100 + 3 * 86400
        data = {"sessions": {
            "p": {"name": "실제 부모", "cwd": "C:/work/Fox", "title": "Fox",
                  "state": "done", "unread_done": True, "updated_at": 90},
            "c": {"name": "실제 자식", "cwd": "C:/work/Fox", "title": "Fox",
                  "state": "working", "updated_at": late, "subagent_parent": "p", "transcript": ""},
        }}
        status = cs.summarize_claude_status(data, now=late)
        self.assertEqual([(r.session_id, r.state, r.level) for r in status.items if r.session_id],
                         [("p", "idle", 1), ("c", "working", 2)])
        self.assertEqual(status.unread_done_count, 0)
        self.assertEqual(cs.summarize_claude_status(data, now=late + 3 * 86400).items, ())


class ClaudePinTests(unittest.TestCase):
    def hook(self, target, sid, name, cwd, event="UserPromptSubmit", now=100):
        cs.record_hook_event({"hook_event_name": event, "session_id": sid, "cwd": cwd, "session_title": name}, path=target, now=now)

    def test_pinned_idle_session_keeps_its_own_folder(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp) / "claude-status.json"
            self.hook(t, "p", "[PM] 주력", "C:/work/Fox", now=100)
            self.hook(t, "c1", "자식", "C:/work/Fox", now=110)
            self.hook(t, "o", "다른 일", "C:/work/Other", event="Stop", now=120)
            cs.acknowledge_claude_status(t, session_id="o", through=120, now=121)  # o는 대기 상태
            rows = cs.read_claude_status(t, now=130, pinned=("o",)).items
            self.assertEqual([(r.state, r.title, r.level, r.pinned) for r in rows], [
                ("folder", "Fox", 0, False),
                ("working", "[PM] 주력", 1, False),
                ("working", "자식", 1, False),
                ("folder", "Other", 0, False),
                ("idle", "다른 일", 1, True),
            ])

    def test_pinned_session_moves_to_the_top_of_its_folder(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp) / "claude-status.json"
            self.hook(t, "p", "[PM] 주력", "C:/work/Fox", now=100)
            self.hook(t, "c1", "자식", "C:/work/Fox", now=110)
            rows = cs.read_claude_status(t, now=130, pinned=("c1",)).items
            self.assertEqual([(r.title, r.level) for r in rows], [("Fox", 0), ("자식", 1), ("[PM] 주력", 1)])


class ClaudeResetWindowTests(unittest.TestCase):
    def test_dropped_window_keeps_previous_value(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-usage.json"
            cu.record_statusline({"rate_limits": {
                "five_hour": {"used_percentage": 11, "resets_at": 1000},
                "seven_day": {"used_percentage": 46, "resets_at": 9000}}}, path=target, now=900)
            cu.record_statusline({"rate_limits": {"seven_day": {"used_percentage": 47, "resets_at": 9000}}}, path=target, now=1100)
            usage = cu.read_claude_usage(target)
            self.assertEqual(usage.five_hour.resets_at, 1000)
            self.assertEqual(usage.seven_day.used, 47)
            self.assertEqual(cu.format_usage_line(usage, now=1100), "5시간 100% · 1주 53% 남음")


class ClaudeDeletedSessionTests(unittest.TestCase):
    def test_parent_disappears_when_transcript_file_is_deleted(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp) / "claude-status.json"
            transcript = Path(tmp) / "p.jsonl"
            transcript.write_text("{}", encoding="utf-8")
            cs.record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "p", "cwd": "C:/work/Fox",
                                  "session_title": "[PM] 주력", "transcript_path": str(transcript)}, path=t, now=100)
            t.with_name("settings.json").write_text('{"pinned_sessions":["p"]}', encoding="utf-8")
            cs.record_hook_event({"hook_event_name": "SessionEnd", "session_id": "p", "reason": "other"}, path=t, now=110)
            self.assertEqual([r.title for r in cs.read_claude_status(t, now=120, pinned=("p",)).items if r.session_id],
                             ["[PM] 주력"])
            transcript.unlink()
            self.assertEqual(cs.read_claude_status(t, now=130, pinned=("p",)).items, ())


class ClaudeReadFailureTests(unittest.TestCase):
    def test_unreadable_file_raises_instead_of_looking_empty(self):
        with TemporaryDirectory() as tmp:
            t = Path(tmp) / "claude-status.json"
            cs.record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "p", "session_title": "[PM] 주력"}, path=t, now=100)
            good = t.read_text(encoding="utf-8")
            t.write_text("{ 쓰는 중", encoding="utf-8")  # 다른 프로세스가 쓰는 도중 같은 깨진 내용
            with self.assertRaises(StatusReadError):
                cs.read_claude_status(t, now=110)
            # 훅도 깨진 파일 위에 빈 상태로 덮어쓰지 않습니다.
            with self.assertRaises(StatusReadError):
                cs.record_hook_event({"hook_event_name": "Stop", "session_id": "x"}, path=t, now=120)
            self.assertEqual(t.read_text(encoding="utf-8"), "{ 쓰는 중")
            t.write_text(good, encoding="utf-8")
            self.assertEqual([r.title for r in cs.read_claude_status(t, now=130).items if r.session_id], ["[PM] 주력"])

    def test_missing_file_is_simply_empty(self):
        with TemporaryDirectory() as tmp:
            self.assertEqual(cs.read_claude_status(Path(tmp) / "none.json", now=1).items, ())


    def test_monitor_refresh_keeps_both_last_good_values_and_recovers_independently(self):
        from concurrent.futures import Future
        from time import time
        from unittest.mock import Mock

        from monitor_app.monitor_preferences import Preferences
        from monitor_app.monitor_session_updates import MonitorSessionUpdates

        def submit(reader, *args, **kwargs):
            future = Future()
            try:
                future.set_result(reader(*args, **kwargs))
            except OSError as exc:
                future.set_exception(exc)
            return future

        def record(now, name, used):
            cu.record_statusline({"rate_limits": {"five_hour": {"used_percentage": used}}}, now=now)
            cs.record_hook_event({
                "hook_event_name": "UserPromptSubmit", "session_id": "s1", "session_title": name,
            }, now=now)

        for usage_fails in (True, False):
            module, function = (cu, "read_claude_usage") if usage_fails else (cs, "read_claude_status")
            with self.subTest(usage_fails=usage_fails), TemporaryDirectory() as tmp, \
                 patch("monitor_app.claude_usage.data_directory", return_value=Path(tmp) / "data"), \
                 patch("monitor_app.claude_status.data_directory", return_value=Path(tmp) / "data"), \
                 patch("monitor_app.antigravity_hook.data_directory", return_value=Path(tmp) / "data"):
                now = time()
                executor = Mock(submit=submit)
                record(now - 2, "before", 20)
                cache = cu.ClaudeUsageCache(demo=False)
                sessions = MonitorSessionUpdates(
                    demo=False, tray=None, background=executor, gpt_path=Path(tmp) / "codex-status.json",
                    approval_watch=None, gpt_alerts_since=now, get_preferences=Preferences, queue_completion_sound=Mock(),
                )
                record(now - 1, "after", 35)
                with patch.object(module, function, side_effect=StatusReadError("temporarily unavailable")):
                    for _ in range(2):
                        cache.poll(executor)
                        sessions.poll_claude()
                self.assertEqual(cache.data.five_hour.used, 20 if usage_fails else 35)
                self.assertEqual(sessions.cl_status.latest_title, "after" if usage_fails else "before")
                for _ in range(3):
                    cache.poll(executor)
                    sessions.poll_claude()
                self.assertEqual(cache.data.five_hour.used, 35)
                self.assertEqual(sessions.cl_status.latest_title, "after")


class ClaudeUsageCommandTests(unittest.TestCase):
    SAMPLE = (
        "You are currently using your subscription to power your Claude Code usage\n\n"
        "Current session: 81% used · resets Nov 28, 6:40am (Asia/Seoul)\n"
        "Current week (all models): 58% used · resets Nov 29, 6am (Asia/Seoul)\n"
        "Current week (Fable): 0% used · resets Nov 29, 6am (Asia/Seoul)\n"
    )

    def test_macos_uses_same_cli_path_for_search_and_process(self):
        import os
        from unittest.mock import Mock

        process = Mock()
        process.communicate.return_value = (b"Current session: 81% used\n", b"")
        with TemporaryDirectory() as directory:
            home = Path(directory)
            output = home / "data" / "claude-usage.json"
            with (patch("monitor_app.claude_usage.sys.platform", "darwin"),
                  patch.object(Path, "home", return_value=home),
                  patch.dict(os.environ, {"PATH": "/usr/bin"}),
                  patch("shutil.which", return_value="/usr/local/bin/claude") as which,
                  patch("subprocess.Popen", return_value=process) as spawn):
                self.assertTrue(cu.refresh_usage_from_cli(output))
            child_env = spawn.call_args.kwargs["env"]
            which.assert_called_once_with("claude", path=child_env["PATH"])
            self.assertEqual(child_env["PATH"].split(os.pathsep)[0], "/usr/bin")
            self.assertIn(str(home / ".local" / "bin"), child_env["PATH"].split(os.pathsep))
            self.assertEqual(cu.read_claude_usage(output).five_hour.used, 81)

    def test_unknown_named_timezone_leaves_reset_time_unknown(self):
        from zoneinfo import ZoneInfoNotFoundError

        with patch("zoneinfo.ZoneInfo", side_effect=ZoneInfoNotFoundError("unknown")):
            parsed = cu.parse_usage_output(self.SAMPLE, now=1_800_000_000)
        self.assertEqual(parsed["five_hour"]["used_percentage"], 81)
        self.assertEqual(parsed["five_hour"]["resets_at"], 0.0)

    def test_parse_usage_output(self):
        from datetime import datetime, timedelta, timezone
        seoul = timezone(timedelta(hours=9))
        now = datetime(2026, 11, 28, 4, 0, tzinfo=seoul).timestamp()
        with patch("zoneinfo.ZoneInfo", return_value=seoul) as zone:
            parsed = cu.parse_usage_output(self.SAMPLE, now=now)
        zone.assert_called_with("Asia/Seoul")
        self.assertEqual(parsed["five_hour"]["used_percentage"], 81)
        self.assertEqual(parsed["seven_day"]["used_percentage"], 58)
        self.assertEqual(parsed["five_hour"]["resets_at"], datetime(2026, 11, 28, 6, 40, tzinfo=seoul).timestamp())
        self.assertEqual(parsed["seven_day"]["resets_at"], datetime(2026, 11, 29, 6, 0, tzinfo=seoul).timestamp())

    def test_parse_usage_output_with_at_between_date_and_time(self):
        from datetime import datetime, timedelta, timezone
        seoul = timezone(timedelta(hours=9))
        now = datetime(2026, 12, 8, 11, 0, tzinfo=seoul).timestamp()
        sample = (
            "Current session: 38% used · resets Dec 8 at 12:50pm (Asia/Seoul)\n"
            "Current week (all models): 22% used · resets Dec 13 at 6am (Asia/Seoul)\n"
        )
        with patch("zoneinfo.ZoneInfo", return_value=seoul):
            parsed = cu.parse_usage_output(sample, now=now)
        self.assertEqual(parsed["five_hour"]["resets_at"], datetime(2026, 12, 8, 12, 50, tzinfo=seoul).timestamp())
        self.assertEqual(parsed["seven_day"]["resets_at"], datetime(2026, 12, 13, 6, 0, tzinfo=seoul).timestamp())

    def test_weekly_reset_preserves_the_explicit_year_from_cli(self):
        from datetime import datetime, timedelta, timezone
        seoul = timezone(timedelta(hours=9))
        now = datetime(2026, 12, 28, 11, 13, tzinfo=seoul).timestamp()
        sample = (
            "Current session: 27% used · resets Dec 28, 12pm (Asia/Seoul)\n"
            "Current week (all models): 45% used · resets Jan 3, 2027, 6am (Asia/Seoul)\n"
            "Current week (Fable): 0% used · resets Jan 3, 2027, 6am (Asia/Seoul)\n"
        )
        with patch("zoneinfo.ZoneInfo", return_value=seoul):
            parsed = cu.parse_usage_output(sample, now=now)
        self.assertEqual(parsed["five_hour"]["resets_at"], datetime(2026, 12, 28, 12, tzinfo=seoul).timestamp())
        self.assertEqual(parsed["seven_day"]["used_percentage"], 45)
        self.assertEqual(parsed["seven_day"]["resets_at"], datetime(2027, 1, 3, 6, tzinfo=seoul).timestamp())

    def test_unknown_text_gives_nothing(self):
        self.assertEqual(cu.parse_usage_output("something else"), {})

    def test_stale_statusline_does_not_overwrite_newer_value(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "claude-usage.json"
            save_status_data({"saved_at": 1000, "five_hour": {"used_percentage": 81, "resets_at": 5000},
                                 "seven_day": {"used_percentage": 58, "resets_at": 9000}}, target)
            stale = {"rate_limits": {"seven_day": {"used_percentage": 46, "resets_at": 9000}}}
            self.assertFalse(cu.record_statusline(stale, path=target, now=900))
            self.assertEqual(cu.read_claude_usage(target).seven_day.used, 58)

    def test_probe_run_hooks_are_ignored(self):
        stdin = io.TextIOWrapper(io.BytesIO(b'{"hook_event_name":"UserPromptSubmit","session_id":"probe"}'), encoding="utf-8")
        with (TemporaryDirectory() as tmp, patch("monitor_app.claude_status.data_directory", return_value=Path(tmp) / "data"),
              patch.dict("os.environ", {PROBE_ENV: "1"}), patch("sys.stdin", stdin)):
            self.assertEqual(cs.main(["hook"]), 0)
            self.assertFalse((Path(tmp) / "data" / "claude-status.json").exists())


class ClaudeUsagePollerTests(unittest.TestCase):
    def test_waits_for_shared_refresh_and_preserves_a_pending_request(self):
        from queue import Empty, Queue
        from threading import Event

        calls = Queue()
        release = Event()

        def fake_refresh(path=None, on_start=None):
            calls.put(True)
            self.assertTrue(release.wait(2))
            return True

        with patch.object(cu, "refresh_usage_from_cli", fake_refresh):
            poller = cu.ClaudeUsagePoller()
            poller.start()
            try:
                with self.assertRaises(Empty):
                    calls.get(timeout=0.05)
                poller.refresh()
                self.assertTrue(calls.get(timeout=1))
                poller.refresh()
                release.set()
                self.assertTrue(calls.get(timeout=1))
            finally:
                release.set()
                poller.close()
                poller.thread.join(2)
        self.assertFalse(poller.thread.is_alive())

    def test_close_kills_running_usage_probe(self):
        import sys
        import threading
        started = threading.Event()
        procs = []

        def slow_refresh(path=None, on_start=None):
            import subprocess
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
            procs.append(proc)
            on_start(proc)
            started.set()
            proc.wait()
            raise RuntimeError("killed")

        with patch.object(cu, "refresh_usage_from_cli", slow_refresh):
            poller = cu.ClaudeUsagePoller()
            poller.start()
            poller.refresh()
            self.assertTrue(started.wait(5))
            poller.close()
            poller.thread.join(5)
        self.assertFalse(poller.thread.is_alive())
        self.assertIsNotNone(procs[0].poll())



class ClaudeModelEffortTests(unittest.TestCase):
    def write_transcript(self, folder, *requests):
        path = Path(folder) / "s.jsonl"
        lines = [json.dumps({"type": "user", "message": {"content": "hi"}})]
        for model, effort in requests:
            lines.append(json.dumps({"type": "api-request", "params": {"model": model, "output_config": {"effort": effort}}}))
            lines.append(json.dumps({"type": "assistant", "message": {"model": model}}))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(path)

    def test_reads_last_request_model_and_effort(self):
        with TemporaryDirectory() as tmp:
            transcript = self.write_transcript(tmp, ("claude-sonnet-5-5", "low"), ("claude-opus-5-5", "high"))
            self.assertEqual(read_transcript_model(transcript), ("claude-opus-5-5", "high"))
            self.assertEqual(read_transcript_model(str(Path(tmp) / "missing.jsonl")), ("", ""))

    def test_background_row_reads_model_before_stop_and_updates_when_transcript_changes(self):
        with TemporaryDirectory() as folder:
            target = Path(folder) / "claude-status.json"
            cs.record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "pm",
                                  "cwd": folder, "session_title": "[PM] Work"}, path=target, now=100)
            transcript = Path(folder) / "s.jsonl"
            cs.record_hook_event({"hook_event_name": "UserPromptSubmit", "session_id": "background",
                                  "cwd": folder, "transcript_path": str(transcript),
                                  "prompt": "Background (from the session tool)"}, path=target, now=101)
            cached_status = target.read_bytes()
            self.write_transcript(folder, ("claude-opus-5-5", "medium"))
            quick = cs.read_claude_status(target, now=105, resolve_transcripts=False)
            self.assertEqual(next(row.model for row in quick.items if row.session_id == "background"), "")
            live = cs.read_claude_status(target, now=105)
            row = next(row for row in live.items if row.session_id == "background")
            self.assertEqual((row.state, row.level, row.model), ("working", 1, "Opus 5.5 · Medium"))

            with transcript.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"type": "api-request", "params": {
                    "model": "claude-sonnet-5-5", "output_config": {"effort": "low"},
                }}) + "\n")
            updated = cs.read_claude_status(target, now=108)
            self.assertEqual(next(row.model for row in updated.items if row.session_id == "background"),
                             "Sonnet 5.5 · Low")
            self.assertEqual(target.read_bytes(), cached_status)

    def test_reads_assistant_metadata_when_no_api_request_is_logged(self):
        with TemporaryDirectory() as folder:
            transcript = Path(folder) / "assistant.jsonl"
            transcript.write_text(json.dumps({"type": "assistant", "message": {"model": "claude-sonnet-5-5"},
                                              "effort": "low"}) + "\n", encoding="utf-8")
            self.assertEqual(read_transcript_model(str(transcript)), ("claude-sonnet-5-5", "low"))

    def test_format_model(self):
        self.assertEqual(cs.format_model("claude-opus-5-5", "high"), "Opus 5.5 · High")
        self.assertEqual(cs.format_model("claude-fable-5-2", "xhigh"), "Fable 5.2 · XHigh")
        self.assertEqual(cs.format_model("claude-sonnet-4-5-20250929[1m]", ""), "Sonnet 4.5")
        self.assertEqual(cs.format_model("custom-model", "medium"), "custom-model · Medium")

    def test_stop_hook_saves_model_and_list_shows_it(self):
        with TemporaryDirectory() as tmp:
            transcript = self.write_transcript(tmp, ("claude-opus-5-5", "medium"))
            target = Path(tmp) / "claude-status.json"
            base = {"session_id": "abc", "cwd": tmp, "transcript_path": transcript}
            cs.record_hook_event(dict(base, hook_event_name="UserPromptSubmit", prompt="q"), path=target, now=100)
            cs.record_hook_event(dict(base, hook_event_name="Stop"), path=target, now=110)
            # 도구 사용 이벤트에서도 모델 값이 유지됨
            cs.record_hook_event(dict(base, hook_event_name="PreToolUse"), path=target, now=120)
            entry = json.loads(target.read_text(encoding="utf-8"))["sessions"]["abc"]
            self.assertEqual((entry["model"], entry["effort"]), ("claude-opus-5-5", "medium"))
            status = cs.read_claude_status(target, now=121, meta_path=Path(tmp) / "none.json")
            row, = (row for row in status.items if row.session_id)
            self.assertEqual(row.model, "Opus 5.5 · Medium")


if __name__ == "__main__":
    unittest.main()
