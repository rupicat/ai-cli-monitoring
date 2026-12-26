"""Verify Claude's public progress and completion stay within the current prompt."""

from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from monitor_app.claude_status import read_claude_status, record_hook_event


class ClaudeTurnPreviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "claude-status.json"
        self.transcript = self.path.with_name("session.jsonl")
        self.transcript.touch()

    def hook(self, event, when, prompt_id, **data):
        return record_hook_event(
            {"session_id": "session", "prompt_id": prompt_id, "hook_event_name": event,
             "cwd": str(self.path.parent), "transcript_path": str(self.transcript), **data},
            path=self.path, now=when,
        )

    def append(self, kind, when, message, **fields):
        with self.transcript.open("a", encoding="utf-8") as stream:
            record = {"type": kind, "sessionId": "session", "isSidechain": False,
                      "timestamp": datetime.fromtimestamp(when, timezone.utc).isoformat(),
                      "message": {"role": kind, **message}, **fields}
            stream.write(json.dumps(record) + "\n")

    def user(self, when, prompt_id, text):
        self.append("user", when, {"content": text}, rowSource="local", promptId=prompt_id)

    def assistant(self, when, text, *, block="text", reason="tool_use", **fields):
        self.append("assistant", when, {"content": [{"type": block, "text": text}], "stop_reason": reason}, **fields)

    def row(self, now):
        row, = (row for row in read_claude_status(self.path, now=now, pinned=("session",)).items if row.session_id)
        return row

    def previous_completion(self):
        self.hook("UserPromptSubmit", 100, "first", prompt="Old request")
        self.user(101, "first", "Old request")
        self.assistant(102, "Old progress sentence.")
        self.assistant(103, "Old finished reply.", reason="end_turn")
        self.hook("Stop", 104, "first", last_assistant_message="Old finished reply.")

    def test_progress_starts_at_current_user_prompt_and_remains_the_first_public_sentence(self):
        self.previous_completion()
        self.assertEqual(self.row(105).reply_preview, "Old finished reply.")
        self.hook("UserPromptSubmit", 110, "second", prompt="New request")
        row = self.row(111)
        self.assertEqual((row.start_preview, row.reply_preview), ("", ""))

        self.user(112, "second", "New request")
        self.assistant(113, "Unpublished reasoning.", block="thinking")
        self.assistant(114, "Different branch.", isSidechain=True)
        self.assistant(115, "Different session.", sessionId="foreign")
        self.assistant(116, "First progress. Additional detail.")
        self.append("user", 117, {"content": [{"type": "tool_result", "content": "Result"}]}, promptId="second")
        self.assistant(118, "Later progress.")
        self.hook("Notification", 119, "second", notification_type="permission_prompt")
        row = self.row(120)
        self.assertEqual((row.state, row.start_preview, row.reply_preview), ("waiting", "First progress.", ""))

        self.assistant(121, "New final reply.", reason="end_turn")
        self.hook("Stop", 122, "second", last_assistant_message="New final reply.")
        row = self.row(123)
        self.assertEqual((row.state, row.start_preview, row.reply_preview), ("done", "", "New final reply."))

    def test_keeps_observed_progress_after_turn_start_leaves_transcript_tail(self):
        self.hook("UserPromptSubmit", 100, "first", prompt="First request")
        self.user(101, "first", "First request")
        self.assistant(102, "Original progress.")
        with patch("monitor_app.claude_transcript.MODEL_SCAN_BYTES", 4096):
            self.assertEqual(self.row(103).start_preview, "Original progress.")
            self.append("user", 104, {"content": [{"type": "tool_result", "content": "x" * 8192}]},
                        promptId="first")
            self.assistant(105, "Later progress.")
            self.assertEqual((self.row(106).state, self.row(106).start_preview),
                             ("working", "Original progress."))

            self.hook("UserPromptSubmit", 107, "second", prompt="Next request")
            self.assertEqual(self.row(107).start_preview, "")
            self.user(108, "second", "Next request")
            self.assistant(109, "New progress.")
            self.assertEqual(self.row(110).start_preview, "New progress.")
            self.hook("Stop", 111, "second", last_assistant_message="Done.")
            self.assertEqual((self.row(112).state, self.row(112).reply_preview), ("done", "Done."))

    def test_tagged_limit_failure_is_idle_until_the_next_request_and_never_a_reply(self):
        self.hook("UserPromptSubmit", 100, "first", prompt="First request")
        self.user(101, "first", "First request")
        self.assistant(104, "You've hit your weekly limit", reason="end_turn",
                       isApiErrorMessage=True, error="rate_limit")
        row = self.row(105)
        self.assertEqual((row.state, row.idle_reason, row.reply_preview), ("idle", "quota_exhausted", ""))
        self.append("api-request", 106, {"content": ""})
        self.assertEqual((self.row(107).state, self.row(107).idle_reason), ("working", ""))
        self.assistant(108, "Rate limited. Please try again later.", reason="stop_sequence",
                       isApiErrorMessage=True, error="rate_limit")
        self.assertEqual(self.row(109).idle_reason, "rate_limited")
        self.append("user", 109.5, {"content": "A newer desktop request"}, rowSource="recorded", promptId="desktop")
        self.assertEqual(self.row(110).idle_reason, "")
        self.user(110, "next", "New request")
        self.assertEqual((self.row(111).state, self.row(111).idle_reason), ("working", ""))

    def test_retry_after_a_recorded_stop_failure_can_resume_and_complete_the_same_prompt(self):
        self.hook("UserPromptSubmit", 100, "first", prompt="Start")
        self.user(101, "first", "Start")
        self.hook("StopFailure", 103, "first", error="rate_limit", error_details="429")
        self.assertEqual(self.row(104).idle_reason, "rate_limited")
        self.append("api-request", 105, {"content": ""})
        self.assertEqual((self.row(106).state, self.row(106).idle_reason), ("working", ""))
        self.assistant(107, "Finished.", reason="end_turn")
        self.hook("Stop", 108, "first", last_assistant_message="Finished.")
        row = self.row(109)
        self.assertEqual((row.state, row.idle_reason, row.reply_preview), ("done", "", "Finished."))

    def test_older_cli_idle_does_not_hide_a_new_turn_recovered_from_the_transcript(self):
        self.hook("UserPromptSubmit", 100, "first", prompt="Old request")
        self.user(101, "first", "Old request")
        self.user(110, "second", "Recovered request")
        self.assistant(111, "Progress on the new request.")
        runtime = self.path.with_name("sessions")
        runtime.mkdir()
        entry = {"sessionId": "session", "status": "idle", "statusUpdatedAt": 105000}
        (runtime / "1.json").write_text(json.dumps(entry), encoding="utf-8")
        status = read_claude_status(self.path, now=113, live_sessions_dir=runtime)
        row, = (item for item in status.items if item.session_id)
        self.assertEqual((row.state, row.prompt, status.working_count),
                         ("working", "Recovered request", 1))

    def test_a_missed_submit_does_not_leave_the_previous_completion_on_screen(self):
        self.previous_completion()
        self.user(110, "second", "Recovered request")
        self.assistant(111, "First new progress.")
        self.hook("Stop", 112, "first", last_assistant_message="Late old reply.")
        row = self.row(113)
        self.assertEqual((row.state, row.prompt, row.start_preview, row.reply_preview),
                         ("working", "Recovered request", "First new progress.", ""))

        self.assistant(114, "Recovered final reply.", reason="end_turn")
        self.hook("Stop", 115, "second", last_assistant_message="Recovered final reply.")
        row = self.row(116)
        self.assertEqual((row.state, row.start_preview, row.reply_preview), ("done", "", "Recovered final reply."))

    def test_final_only_reasoning_and_tail_without_a_prompt_boundary_do_not_show_as_progress(self):
        self.previous_completion()
        self.hook("UserPromptSubmit", 110, "second", prompt="New request")
        self.user(111, "second", "New request")
        self.assistant(112, "Unpublished reasoning.", block="thinking")
        self.assistant(113, "Final-only text.", reason="end_turn")
        row = self.row(114)
        self.assertEqual((row.state, row.start_preview, row.reply_preview), ("working", "", ""))

        self.append("user", 115, {"content": [{"type": "tool_result", "content": "x" * 8192}]}, promptId="second")
        self.assistant(116, "An unverified later progress message.")
        with patch("monitor_app.claude_transcript.MODEL_SCAN_BYTES", 4096):
            self.assertEqual(self.row(117).start_preview, "")


if __name__ == "__main__":
    unittest.main()
