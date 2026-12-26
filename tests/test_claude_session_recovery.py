"""Check recovery of recent Claude project turns without running a CLI."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from monitor_app.claude_session_recovery import discover
from monitor_app.session_discovery import recover
from monitor_app.status_store import load_status_strict


class ClaudeRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.path = self.home / ".claude/projects/project/child.jsonl"
        self.path.parent.mkdir(parents=True)
        self.target = self.home / "monitor.json"
        self.since = time.time() - 60

    def append(self, kind, seconds, content, reason=None, **extra):
        row = dict(type=kind, sessionId="child", timestamp=datetime.fromtimestamp(
            self.since + seconds, timezone.utc).isoformat(),
            message=dict(role=kind, content=content, stop_reason=reason), **extra)
        with self.path.open("a", encoding="utf-8") as stream:
            print(json.dumps(row), file=stream)

    def test_completion_preserves_parent_and_new_prompt_drops_old_reply(self):
        self.append("derived-from", 0, "", sessions=[dict(type="claude_code_session", via="launch",
                                                         started="child", id="parent")])
        self.append("user", 1, "Start", promptId="a", cwd="project")
        self.append("assistant", 2, [dict(type="thinking", thinking="private"),
                                     dict(type="text", text="Ready")], "end_turn")
        self.assertEqual(recover("claude", self.target, self.home, self.since), 1)
        entry = load_status_strict(self.target)["sessions"]["child"]
        self.assertEqual((entry["state"], entry["reply_preview"], entry["subagent_parent"]),
                         ("done", "Ready", "parent"))
        self.assertFalse(discover(self.home, self.since, {"child": dict(entry, unread_done=False)}))
        self.append("user", 3, "Next", promptId="b")
        self.append("assistant", 4, [dict(type="tool_use")], "tool_use")
        self.assertEqual(recover("claude", self.target, self.home, self.since, {self.path}), 1)
        entry = load_status_strict(self.target)["sessions"]["child"]
        self.assertEqual((entry["state"], entry["reply_preview"], entry["prompt"]), ("working", "", "Next"))

    def test_quota_failure_without_hooks_is_recovered_as_idle(self):
        self.append("user", 1, "Start", promptId="new", cwd="project")
        self.append("assistant", 2, [dict(type="text", text="You've hit your weekly limit")],
                    "end_turn", isApiErrorMessage=True, error="rate_limit")
        self.assertEqual(recover("claude", self.target, self.home, self.since), 1)
        entry = load_status_strict(self.target)["sessions"]["child"]
        self.assertEqual((entry["state"], entry["idle_reason"], entry["unread_done"], entry["reply_preview"]),
                         ("idle", "quota_exhausted", False, ""))

    def test_interrupt_and_delayed_hook(self):
        self.append("user", 1, "Start", promptId="a")
        self.append("user", 2, "[Request interrupted by user]", rowSource="harness", promptId="a")
        entry = discover(self.home, self.since, {})["child"]
        self.assertEqual((entry["state"], entry["unread_done"]), ("idle", False))
        self.assertTrue(entry["interrupted"])
        self.assertFalse(discover(self.home, self.since, {"child": dict(entry, updated_at=self.since + 10)}))

    def test_local_command_only_is_not_recovered_as_working(self):
        self.append("user", 1, "<local-command-caveat>Local command.</local-command-caveat>",
                    promptId="exit", isMeta=True, entrypoint="cli")
        self.append("user", 2, "<command-name>/exit</command-name><command-message>exit</command-message>"
                    "<command-args></command-args>", promptId="exit", entrypoint="cli")
        self.append("user", 3, "<local-command-stdout></local-command-stdout>", promptId="exit", entrypoint="cli")
        self.assertFalse(discover(self.home, self.since, {}, changed={self.path}))

    def test_local_command_keeps_the_previous_real_turn(self):
        self.append("user", 1, "/review-project", promptId="review")
        self.append("assistant", 2, [dict(type="text", text="Review complete.")], "end_turn")
        self.append("user", 3, [dict(type="text", text="<local-command-stdout>Usage</local-command-stdout>")],
                    promptId="usage", entrypoint="cli")
        entry = discover(self.home, self.since, {})["child"]
        self.assertEqual((entry["state"], entry["prompt_id"], entry["reply_preview"]),
                         ("done", "review", "Review complete."))

    def test_no_boundary_or_unrelated_change(self):
        self.append("assistant", 1, "Old", "end_turn")
        self.append("user", 2, "Internal", isSidechain=True, promptId="b")
        self.assertFalse(discover(self.home, self.since, {}))
        self.append("user", 3, "New", promptId="c")
        self.assertFalse(discover(self.home, self.since, {}, changed={self.target}))
        self.assertFalse(discover(self.home, self.since + 5, {}))
