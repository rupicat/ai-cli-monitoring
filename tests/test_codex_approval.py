"""Verify Codex approval refreshes and watcher recovery."""

import base64
from concurrent.futures import Future
from pathlib import Path
from threading import Event
import time
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from monitor_app import monitor_session_updates as updates
from monitor_app.monitor_preferences import Preferences
from monitor_app.codex_approval import CodexApprovalWatch


def encode(title):
    return base64.b64encode(title.encode("utf-8")).decode("ascii") + "\n"


class CodexApprovalWatchTests(unittest.TestCase):
    def test_memory_recycle_discards_old_snapshot_and_starts_replacement(self):
        watch = CodexApprovalWatch(Path("unused"))
        replacement_is_ready = Event()
        replacement_closed = Event()
        stale = MagicMock(pid=100, returncode=75)
        stale.stdout = iter([encode("Previous approval")])
        fresh = MagicMock(pid=101, returncode=0)

        def output():
            yield encode("Current approval")
            replacement_is_ready.set()
            if not replacement_closed.wait(2):
                raise AssertionError("The replacement watcher was not shut down")

        fresh.stdout = output()
        fresh.stdin.close.side_effect = replacement_closed.set

        with (
            patch.object(watch, "_executable", return_value=Path("watch.exe")),
            patch.object(watch._stopping, "wait", return_value=False),
            patch("monitor_app.codex_approval.subprocess.CREATE_NO_WINDOW", 0, create=True),
            patch("monitor_app.codex_approval.subprocess.Popen", side_effect=[stale, fresh]) as popen,
            patch("monitor_app.codex_approval.limit_child_memory") as limit,
        ):
            watch.start()
            try:
                self.assertTrue(replacement_is_ready.wait(2))
                self.assertEqual(watch.titles, frozenset({"Current approval"}))
                self.assertEqual(popen.call_count, 2)
                self.assertEqual(limit.call_args_list, [call(100, 512 << 20), call(101, 512 << 20)])
            finally:
                watch.close()
                watch._thread.join(timeout=2)
            self.assertFalse(watch._thread.is_alive())
            self.assertEqual(watch.titles, frozenset())


class CodexApprovalRefreshTests(unittest.TestCase):
    def setUp(self):
        self.watch = Mock(spec=CodexApprovalWatch, titles=frozenset())
        self.now = time.time()
        executor = Mock()
        executor.submit.side_effect = self.submit_snapshot
        with patch.object(updates, "read_antigravity_status", return_value=updates.AntigravityStatus()), \
             patch.object(updates.cs, "read_claude_status", return_value=updates.cs.ClaudeStatus()):
            self.monitor = updates.MonitorSessionUpdates(
                demo=False, tray=None, background=executor, gpt_path=Path("unused"), approval_watch=self.watch,
                gpt_alerts_since=self.now, get_preferences=Preferences, queue_completion_sound=Mock(),
            )
        self.monitor.poll_gpt()

    def submit_snapshot(self, *_args):
        self.future = Future()
        return self.future

    def deliver(self, data, children, *, rescan):
        self.watch.refresh_windows.reset_mock()
        self.future.set_result((data, (1, 1), children, {}, frozenset()))
        self.monitor.poll_gpt()
        if rescan:
            self.watch.refresh_windows.assert_called_once_with(status_changed=True)
        else:
            self.watch.refresh_windows.assert_not_called()
        return {row.session_id: row for row in self.monitor.gpt_status.items if row.session_id}

    def test_metadata_redraws_without_scanning_and_delayed_badge_updates_without_hook(self):
        entry = dict(state="working", turn_id="turn-1", updated_at=self.now, cwd="workspace")
        row = self.deliver({"sessions": {"s": entry}}, {}, rescan=True)["s"]
        self.assertEqual((row.title, row.state), ("Codex", "working"))
        self.watch.titles = frozenset({"Review"})
        entry = dict(entry, name="Review")
        row = self.deliver({"sessions": {"s": entry}}, {}, rescan=True)["s"]
        self.assertEqual((row.title, row.state), ("Review", "approval_required"))
        entry = dict(entry, model="gpt-6.2-sol", reasoning_effort_model="gpt-6.2-sol",
                     reasoning_effort="high", prompt="Updated prompt", updated_at=self.now + 1)
        row = self.deliver({"sessions": {"s": entry}}, {}, rescan=False)["s"]
        self.assertEqual((row.model, row.prompt, row.state), ("gpt-6.2-sol · High", "Updated prompt", "approval_required"))
        for titles, state in ((frozenset(), "working"), (frozenset({"Review"}), "approval_required")):
            self.watch.titles = titles
            self.monitor.poll_gpt()
            self.assertEqual(next(row.state for row in self.monitor.gpt_status.items if row.session_id == "s"), state)
            self.watch.refresh_windows.assert_not_called()

    def test_turn_and_overlapping_permission_requests_keep_the_session_visible(self):
        entry = dict(state="working", name="Review", turn_id="turn-1", updated_at=self.now)

        def publish(**changes):
            nonlocal entry
            entry = dict(entry, **changes)
            return self.deliver({"sessions": {"s": entry}}, {}, rescan=True)["s"].state

        self.assertEqual(publish(), "working")
        self.assertEqual(publish(turn_id="turn-2"), "working")
        request = [["one", "shell_command"]]
        self.assertEqual(publish(state="waiting", pending_requests=request), "working")
        self.assertEqual(publish(updated_at=self.now + 1), "working")
        self.assertEqual(publish(pending_requests=request + [["two", "request_user_input"]]), "waiting")
        self.assertEqual(publish(pending_requests=request), "working")
        self.watch.titles = frozenset({"Review"})
        self.assertEqual(publish(state="done", pending_requests=[], unread_done=True), "done")

    def test_child_only_snapshot_changes_are_seen_when_the_parent_file_is_unchanged(self):
        parent = dict(state="working", name="Review", updated_at=self.now)
        data = {"sessions": {"p": parent}}
        self.watch.titles = frozenset({"Review"})
        self.assertEqual(self.deliver(data, {}, rescan=True)["p"].state, "approval_required")
        child = dict(parent, subagent_parent="p", model="m")
        rows = self.deliver(data, {"c": child}, rescan=True)
        self.assertEqual({sid: row.state for sid, row in rows.items()}, {"p": "working", "c": "working"})
        child = dict(child, model="new-model")
        rows = self.deliver(data, {"c": child}, rescan=False)
        self.assertEqual((rows["c"].model, rows["c"].level), ("new-model", rows["p"].level + 1))
        child = dict(child, updated_at=self.now + 1)  # The child tracker has no turn ID.
        self.assertEqual(self.deliver(data, {"c": child}, rescan=True)["c"].state, "working")
        rows = self.deliver(data, {}, rescan=True)
        self.assertEqual({sid: row.state for sid, row in rows.items()}, {"p": "approval_required"})
