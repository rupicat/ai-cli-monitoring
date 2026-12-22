"""Verify how the monitor acknowledges individual completions across session refreshes."""
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from monitor_app import monitor_session_updates as updates
from monitor_app.antigravity_hook import summarize_antigravity_status
from monitor_app.status_store import load_status_strict, save_status_data
from monitor_app.monitor_preferences import Preferences
from monitor_app.session_tree import SessionRow


class SessionCompletionTests(unittest.TestCase):
    def test_codex_recovery_and_acknowledgment_can_share_one_refresh(self):
        recovered = {"sessions": {"s1": {"state": "done"}}}
        acknowledged = {"sessions": {"s1": {"state": "done", "unread_done": False}}}
        old = {"sessions": {}}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "codex-status.json"
            path.touch()
            sessions = Mock()
            sessions.reconcile.return_value = recovered
            subagents = Mock(entries={})
            with patch("monitor_app.monitor_session_updates.read_codex_data", return_value=old), \
                 patch("monitor_app.monitor_session_updates.acknowledge_codex_status", return_value=acknowledged) as ack:
                result, _, _, did_ack, _ = updates.read_gpt_status_snapshot(path, old, None, sessions, subagents, (), {"s1": 100.0})
            subagents.refresh.assert_called_once_with(recovered, ())
            ack.assert_called_once_with(path, session_id="s1", through=100.0, subagents={})
        self.assertEqual(did_ack, {"s1": 100.0})
        self.assertIs(result, acknowledged)

    def test_codex_keeps_new_clicks_and_retries_only_the_failed_session(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "codex-status.json"
            executor = Mock()
            futures = []

            def submit(*args):
                future = Future()
                futures.append(future)
                return future

            executor.submit.side_effect = submit
            with patch.object(updates, "read_antigravity_status", return_value=updates.AntigravityStatus()), \
                 patch.object(updates.cs, "read_claude_status", return_value=updates.cs.ClaudeStatus()):
                monitor = updates.MonitorSessionUpdates(
                    demo=False, tray=None, background=executor, gpt_path=path, approval_watch=None,
                    gpt_alerts_since=0, get_preferences=Preferences, queue_completion_sound=Mock(),
                )
            monitor.acknowledge_gpt(SessionRow("done", updated_at=10, session_id="a"))
            monitor.acknowledge_gpt(SessionRow("done", updated_at=20, session_id="b"))
            monitor.acknowledge_gpt(SessionRow("done", updated_at=30, session_id="a"))
            first_batch = executor.submit.call_args.args[-1]
            self.assertEqual(first_batch, {"a": 10})
            futures[0].set_result(({"sessions": {}}, (0, 0), {}, first_batch, frozenset()))
            monitor.poll_gpt()
            self.assertEqual(executor.submit.call_args.args[-1], {"a": 30, "b": 20})
            futures[1].set_result(({"sessions": {}}, (0, 0), {}, {"b": 20}, frozenset()))
            monitor.poll_gpt()
            self.assertEqual(executor.submit.call_args.args[-1], {"a": 30})
            futures[2].set_result(({"sessions": {}}, (0, 0), {}, {"a": 30}, frozenset()))
            monitor.poll_gpt()
            self.assertEqual(executor.submit.call_args.args[-1], {})

    def test_claude_click_keeps_transcript_verified_state_until_background_read(self):
        done = SessionRow("done", "done", updated_at=20, session_id="a")
        verified = updates.cs.ClaudeStatus(unread_done_count=1, items=(done,))
        stale = updates.cs.ClaudeStatus(waiting_count=1, items=(SessionRow("waiting", "interrupted", session_id="b"),))
        executor = Mock()
        with patch.object(updates.cs, "read_claude_status", return_value=verified), \
             patch.object(updates, "read_antigravity_status", return_value=updates.AntigravityStatus()), \
             patch.object(updates.cs, "acknowledge_claude_status", return_value=stale):
            monitor = updates.MonitorSessionUpdates(
                demo=False, tray=None, background=executor, gpt_path=Path("unused"), approval_watch=None,
                gpt_alerts_since=0, get_preferences=Preferences, queue_completion_sound=Mock(),
            )
            self.assertTrue(monitor.acknowledge_claude(done))
            self.assertIs(monitor.cl_status, verified)
            executor.submit.assert_called_once()
            executor.submit.return_value.result.return_value = updates.cs.ClaudeStatus()
            monitor.poll_claude()
            self.assertFalse(monitor.cl_status.items)

    def test_codex_closed_subagent_is_silent_even_before_display_cache_catches_up(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "codex-status.json"
            with closing(sqlite3.connect(root / "state_5.sqlite")) as conn:
                conn.execute("CREATE TABLE thread_spawn_edges (parent_thread_id, child_thread_id, status)")
                conn.execute("INSERT INTO thread_spawn_edges VALUES (?, ?, ?)", ("parent", "child", "closed"))
                conn.commit()
            subagents = updates.CodexSubagentTracker(root)
            subagents.next_check = float("inf")
            sessions = Mock()
            sessions.reconcile.return_value = None
            sound = Mock()
            monitor = updates.MonitorSessionUpdates(
                demo=True, tray=None, background=Mock(), gpt_path=path, approval_watch=None,
                gpt_alerts_since=time.time() - 2, get_preferences=Preferences, queue_completion_sound=sound,
            )
            data = {"sessions": {}}
            stamp = None
            for session_id in ("child", "parent"):
                data["sessions"][session_id] = dict(state="done", unread_done=True, updated_at=time.time())
                save_status_data(data, path)
                snapshot = updates.read_gpt_status_snapshot(
                    path, monitor._gpt_data, stamp, sessions, subagents, (), {},
                )
                stamp = snapshot[1]
                monitor._gpt_pending = Future()
                monitor._gpt_pending.set_result(snapshot)
                monitor.poll_gpt()
                self.assertEqual(sound.call_count, int(session_id == "parent"))
            sound.assert_called_once_with("codex")
            self.assertEqual(monitor.gpt_status.unread_done_count, 2)

    def test_antigravity_child_does_not_sound_even_if_parent_is_missing(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "antigravity-status.json"
            sound = Mock()
            tray = Mock()
            with patch.object(updates, "antigravity_status_path", return_value=path), \
                 patch.object(updates.cs, "read_claude_status", return_value=updates.cs.ClaudeStatus()):
                monitor = updates.MonitorSessionUpdates(
                    demo=False, tray=tray, background=Mock(), gpt_path=root / "codex-status.json",
                    approval_watch=None, gpt_alerts_since=0, get_preferences=Preferences, queue_completion_sound=sound,
                )
            data = {"sessions": {}, "last_completed_at": 0}
            for sid, parent_id, stamp in (("child", "parent", 20), ("parent", "", 21)):
                data["last_completed_at"] = stamp
                data["sessions"][sid] = dict(state="done", unread_done=True, updated_at=stamp,
                                            title=sid, parent_id=parent_id)
                status = summarize_antigravity_status(data, now=22, db_path=root / "missing.sqlite")
                with patch.object(monitor._ag_reader, "poll", return_value=status):
                    monitor.poll_antigravity()
                self.assertEqual(monitor.ag_status.unread_done_count, len(data["sessions"]))
                self.assertEqual(sound.call_count, int(sid == "parent"))
                self.assertEqual(tray.show_notification.call_count, int(sid == "parent"))
            sound.assert_called_once_with("antigravity")

    def test_claude_internal_completion_is_silent_until_the_parent_finishes(self):
        sound = Mock()
        with patch.object(updates.cs, "read_claude_status", return_value=updates.cs.ClaudeStatus()), \
             patch.object(updates, "read_antigravity_status", return_value=updates.AntigravityStatus()):
            monitor = updates.MonitorSessionUpdates(
                demo=False, tray=None, background=Mock(), gpt_path=Path("unused"), approval_watch=None,
                gpt_alerts_since=0, get_preferences=Preferences, queue_completion_sound=sound,
            )
        child = SessionRow("done", "child", updated_at=20, session_id="child", is_subagent=True, is_internal=True)
        with patch.object(monitor._cl_reader, "poll", return_value=updates.cs.ClaudeStatus(items=(child,))):
            monitor.poll_claude()
        sound.assert_not_called()

        parent = SessionRow("done", "parent", updated_at=21, session_id="parent", is_parent=True)
        finished = updates.cs.ClaudeStatus(last_completed_at=21, unread_done_count=1, items=(parent, child))
        with patch.object(monitor._cl_reader, "poll", return_value=finished):
            monitor.poll_claude()
            monitor.poll_claude()
        sound.assert_called_once_with("claude")

    def test_completion_audio_depends_on_the_foreground_service_for_all_three(self):
        now = time.time()
        pairs = (("claude", "codex"), ("codex", "antigravity"), ("antigravity", "claude"))
        for provider, other in pairs:
            for foreground in (provider, other, None):
                with self.subTest(provider=provider, foreground=foreground), TemporaryDirectory() as tmp:
                    sound, tray = Mock(), Mock()
                    with (patch.object(updates.cs, "read_claude_status", return_value=updates.cs.ClaudeStatus()),
                          patch.object(updates, "read_antigravity_status", return_value=updates.AntigravityStatus())):
                        monitor = updates.MonitorSessionUpdates(
                            demo=False, tray=tray, background=Mock(), gpt_path=Path(tmp) / "codex-status.json",
                            approval_watch=None, gpt_alerts_since=now - 1, get_preferences=Preferences,
                            queue_completion_sound=sound,
                        )
                    lookup = Mock(return_value=foreground)
                    monitor.watch_completion_focus(lookup)
                    row = SessionRow("done", "Project", updated_at=now, session_id="finished")
                    if provider == "codex":
                        data = {"sessions": {"finished": dict(state="done", unread_done=True, updated_at=now)}}
                        def poll():
                            monitor._gpt_pending = Future()
                            monitor._gpt_pending.set_result((data, None, {}, {}, frozenset()))
                            monitor.poll_gpt()
                        status_attr = "gpt_status"
                    else:
                        if provider == "claude":
                            reader, poll, status_type = monitor._cl_reader, monitor.poll_claude, updates.cs.ClaudeStatus
                            status_attr = "cl_status"
                        else:
                            reader, poll, status_type = monitor._ag_reader, monitor.poll_antigravity, updates.AntigravityStatus
                            status_attr = "ag_status"
                        reader.poll = Mock(return_value=status_type(items=(row,), last_completed_at=now,
                                                                  unread_done_count=1, latest_title=row.title))
                    poll()
                    self.assertEqual(getattr(monitor, status_attr).unread_done_count, 1)
                    lookup.assert_called_once_with()
                    if foreground == provider:
                        sound.assert_not_called()
                    else:
                        sound.assert_called_once_with(provider)
                    if provider == "codex":
                        tray.show_notification.assert_not_called()
                    else:
                        self.assertEqual(tray.show_notification.call_args.kwargs, {"silent": foreground == provider})
                    sound.reset_mock()
                    lookup.return_value = other
                    poll()
                    sound.assert_not_called()  # Switching away does not replay an old completion.

    def test_focus_clears_only_that_service_and_click_clears_only_that_row(self):
        through = time.time()
        service_names = ("antigravity", "claude", "codex")
        sessions = {
            sid: dict(state=state, updated_at=through + offset, unread_done=state == "done", name=sid)
            for sid, state, offset in (("click", "done", -4), ("other-a", "done", -3),
                                       ("other-b", "done", -2), ("later", "done", 1),
                                       ("working", "working", -1))
        }

        with TemporaryDirectory() as tmp, ThreadPoolExecutor() as background:
            root = Path(tmp)
            paths = {provider: root / f"{provider}-status.json" for provider in service_names}
            for path in paths.values():
                save_status_data({"sessions": sessions}, path)
            tracker = updates.CodexSubagentTracker(root)
            tracker.entries = {
                "child": dict(name="child", state="done", updated_at=through - 1, subagent_parent="other-a"),
                "later-child": dict(name="later-child", state="done", updated_at=through + 1, subagent_parent="other-a"),
            }
            tracker.next_check = float("inf")
            with patch.object(updates, "antigravity_status_path", return_value=paths["antigravity"]), \
                 patch.object(updates.cs, "claude_status_path", return_value=paths["claude"]), \
                 patch.object(updates.cs, "claude_sessions_path", return_value=root / "claude-sessions.json"), \
                 patch("monitor_app.antigravity_hook.lookup_session_states", return_value=(set(), {})), \
                 patch.object(updates, "CodexSessionTracker", return_value=updates.CodexSessionTracker(root)), \
                 patch.object(updates, "CodexSubagentTracker", return_value=tracker):
                monitor = updates.MonitorSessionUpdates(
                    demo=False, tray=None, background=background, gpt_path=paths["codex"],
                    approval_watch=None, gpt_alerts_since=through + 2, get_preferences=Preferences,
                    queue_completion_sound=Mock(),
                )
                providers = {
                    "antigravity": ("ag_status", monitor.acknowledge_antigravity, monitor.poll_antigravity),
                    "claude": ("cl_status", monitor.acknowledge_claude, monitor.poll_claude),
                    "codex": ("gpt_status", monitor.acknowledge_gpt, monitor.poll_gpt),
                }

                def unread(provider):
                    return {sid for sid, entry in load_status_strict(paths[provider])["sessions"].items()
                            if entry.get("unread_done")}

                def wait_for(poll, matches):
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        poll()
                        if matches():
                            return
                        time.sleep(.01)
                    self.fail("expected completion state did not appear")

                for provider, (attribute, acknowledge, poll) in providers.items():
                    def rows():
                        return {row.session_id: row.state for row in getattr(monitor, attribute).items}

                    wait_for(poll, lambda: rows().get("click") == "done")
                    row = next(row for row in getattr(monitor, attribute).items if row.session_id == "click")
                    self.assertTrue(acknowledge(row))
                    wait_for(poll, lambda: unread(provider) == {"other-a", "other-b", "later"})
                    self.assertEqual(rows().get("other-a"), "done")

                for provider, (attribute, _, poll) in providers.items():
                    before = {other: unread(other) for other in providers if other != provider}
                    monitor.acknowledge_focused_service(provider, through)
                    wait_for(poll, lambda: unread(provider) == {"later"} and
                             not any(row.session_id == "other-b" for row in getattr(monitor, attribute).items))
                    for other, unread_before in before.items():
                        self.assertEqual(unread(other), unread_before)
                    current = {row.session_id: row.state for row in getattr(monitor, attribute).items}
                    self.assertEqual(current["later"], "done")
                    self.assertEqual(current["working"], "working")
                    if provider == "codex":
                        self.assertNotIn("child", current)
                        self.assertEqual(current["later-child"], "done")

    def test_demo_click_keeps_other_same_title_completions_and_running_sessions(self):
        monitor = updates.MonitorSessionUpdates(
            demo=True, tray=None, background=Mock(), gpt_path=Path("unused"), approval_watch=None,
            gpt_alerts_since=0, get_preferences=Preferences, queue_completion_sound=Mock(),
        )
        clicked = SessionRow("done", "same", updated_at=20, session_id="a", pinned=True)
        other = SessionRow("done", "same", updated_at=19, session_id="b")
        running = SessionRow("working", "same", updated_at=21, session_id="c")
        for name, acknowledge in (("cl_status", monitor.acknowledge_claude),
                                  ("ag_status", monitor.acknowledge_antigravity)):
            with self.subTest(provider=name):
                setattr(monitor, name, replace(getattr(monitor, name), unread_done_count=2, items=(clicked, other, running)))
                self.assertFalse(acknowledge(running))
                self.assertTrue(acknowledge(replace(clicked, level=2)))
                status = getattr(monitor, name)
                self.assertEqual(status.items, (replace(clicked, state="idle"), other, running))
                self.assertEqual(status.unread_done_count, 1)
