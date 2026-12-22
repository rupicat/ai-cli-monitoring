"""Check how sessions nest under their parents and fold into folders and pages."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from monitor_app.antigravity_hook import summarize_antigravity_status
from monitor_app.claude_status import summarize_claude_status
from monitor_app.codex_status import summarize_codex_status
from monitor_app.monitor_session_folders import FolderControl, fold_session_folders, folder_pages
from monitor_app.session_tree import SessionRow


class SessionFolderTests(unittest.TestCase):
    def test_all_services_nest_only_recorded_children_even_when_pinned(self):
        parent, child, peer = (
            "00000000-0000-4000-8000-000000000001",
            "00000000-0000-4000-8000-000000000002",
            "00000000-0000-4000-8000-000000000003",
        )
        with TemporaryDirectory() as directory:
            folder = Path(directory) / "Workspace"
            folder.mkdir()
            entries = {}
            for sid, title, state, started_at in ((parent, "[PM] Lead", "idle", 1),
                                                  (child, "Delegated", "working", 2),
                                                  (peer, "Independent", "working", 3)):
                path = folder / f"{sid}.jsonl"
                record = {"type": "queue-operation", "sessionId": sid}
                if sid == child:
                    record = {"type": "derived-from", "v": 1, "sessionId": child, "sessions": [
                        {"type": "claude_code_session", "id": parent, "via": "launch", "started": child},
                    ]}
                path.write_text(json.dumps(record) + "\n", encoding="utf-8")
                entries[sid] = dict(name=title, title=folder.name, state=state, updated_at=10,
                                    started_at=started_at, cwd=str(folder), workspace=str(folder),
                                    transcript=str(path))
            claude = summarize_claude_status({"sessions": entries}, now=11, pinned=(child,), resolve_transcripts=True)
            antigravity = summarize_antigravity_status(
                {"sessions": {**entries, child: {**entries[child], "parent_id": parent}}},
                now=11, pinned=(child,), db_path=folder / "missing.sqlite",
            )
            codex = summarize_codex_status(
                {"sessions": {parent: entries[parent], peer: entries[peer]}}, now=11, pinned=(child,),
                subagents={child: {**entries[child], "subagent_parent": parent}},
            )
        for service, status in (("Claude", claude), ("Antigravity", antigravity), ("Codex", codex)):
            with self.subTest(service=service):
                rows = status.items
                self.assertEqual([(r.session_id, r.level, r.pinned) for r in rows],
                                 [("", 0, False), (parent, 1, False), (child, 2, True), (peer, 1, False)])
                self.assertTrue(rows[1].is_parent)
                self.assertEqual(rows[1].title, "[PM] Lead")
                self.assertEqual([row.is_subagent for row in rows], [False, False, True, False])
                closed_children = fold_session_folders(rows, set(), "en")
                group = closed_children[2]
                self.assertEqual((group.state, group.folder_key, group.expanded), ("subagents", parent, False))
                self.assertIn("Working 1", group.summary)
                self.assertFalse(any(row.session_id == child for row in closed_children))
                open_rows = fold_session_folders(rows, {("subagents", parent)}, "en")
                containing_child = next(page for page in folder_pages(open_rows, 2)
                                        if any(row.session_id == child for row in page))
                self.assertEqual([row.session_id for row in containing_child], ["", parent, "", child])
                collapsed = fold_session_folders(rows, {("folder", open_rows[0].folder_key)}, "en")
                self.assertEqual(len(collapsed), 1)
                self.assertIn("Working 2", collapsed[0].summary)

    def test_all_services_hide_old_pm_rows_and_keep_pins_and_parents_of_visible_children(self):
        now = 90_000
        sessions = {
            "main": {"name": "[PM] Main", "state": "idle", "updated_at": 1},
            "stale": {"name": "[PM] Stale", "state": "done", "unread_done": True, "updated_at": 2},
            "pinned": {"name": "[PM] Pinned", "state": "done", "unread_done": True, "updated_at": 3},
            "child": {"name": "Child", "state": "working", "updated_at": now,
                      "parent_id": "main", "subagent_parent": "main"},
            "idle": {"name": "[PM] Idle", "state": "idle", "updated_at": now},
        }
        data = {"sessions": sessions}
        for summarize in (summarize_claude_status, summarize_antigravity_status, summarize_codex_status):
            with self.subTest(service=summarize.__name__):
                status = summarize(data, now=now, pinned=("pinned",))
                rows = {row.session_id: row for row in status.items if row.session_id}
                self.assertEqual(set(rows), {"main", "pinned", "child"})
                self.assertEqual((rows["main"].title, rows["main"].state, rows["main"].is_parent),
                                 ("[PM] Main", "idle", True))
                self.assertEqual((rows["pinned"].title, rows["pinned"].state, rows["pinned"].pinned),
                                 ("[PM] Pinned", "idle", True))
                self.assertEqual((rows["child"].level, rows["child"].is_subagent), (2, True))
                self.assertEqual(status.unread_done_count, 0)

    def test_folder_paging_keeps_the_parent_with_a_subagent(self):
        folder = SessionRow("folder", "Project")
        parent = SessionRow("idle", "Parent", session_id="parent", level=1, is_parent=True)
        child = SessionRow("idle", "Child", session_id="child", level=2, pinned=True)
        peer = SessionRow("working", "Peer", session_id="peer", level=1)
        other_folder = SessionRow("folder", "Another project")
        other_peer = replace(peer, session_id="other-peer")
        pages = folder_pages((folder, parent, child, peer, other_folder, other_peer), 1)
        self.assertEqual(pages, [(folder, parent), (folder, parent, child), (folder, peer),
                                 (other_folder, other_peer)])
        self.assertEqual(folder_pages((folder, parent, other_folder, other_peer), 2),
                         [(folder, parent, other_folder, other_peer)])

    def test_nested_subagents_fold_independently_and_show_interrupted_summary(self):
        parent = SessionRow("working", "Parent", session_id="p", level=1, is_parent=True)
        child = SessionRow("idle", "Child", session_id="c", level=2, is_subagent=True, is_parent=True)
        nested = SessionRow("idle", "Nested", session_id="n", level=3, is_subagent=True, interrupted=True)
        peer = SessionRow("done", "Peer", session_id="x", level=1)
        items = (SessionRow("folder", "Project"), parent, child, nested, peer)
        closed = fold_session_folders(items, set(), "ko")
        self.assertEqual(closed[2].summary, "중단 1")
        self.assertEqual(closed[-1], peer)
        partial = fold_session_folders(items, {("subagents", "p")}, "ko")
        self.assertNotIn("n", [row.session_id for row in partial])
        opened = fold_session_folders(items, {("subagents", "p"), ("subagents", "c")}, "ko")
        self.assertEqual([row.level for row in opened], [0, 1, 2, 3, 4, 5, 1])
        self.assertTrue(opened[-2].interrupted)

    def test_subsession_and_internal_agent_counts_have_distinct_labels(self):
        parent = SessionRow("working", "Parent", session_id="p", level=1, is_parent=True)
        child = SessionRow("working", "Child", session_id="c", level=2, is_subagent=True, is_subsession=True)
        agent = SessionRow("working", "Agent", session_id="a", level=2, is_subagent=True, is_internal=True)
        folder = SessionRow("folder", "Project")
        self.assertEqual(fold_session_folders((folder, parent, child), set(), "ko")[-1].title, "서브 세션 1개")
        self.assertEqual(fold_session_folders((folder, parent, child, agent), set(), "ko")[-1].title,
                         "서브 세션 1개 · 서브 에이전트 1개")

    def test_folder_controls_keep_counts_pins_and_active_children(self):
        first = SessionRow("folder", "Project", folder_key="/one/Project")
        second = SessionRow("folder", "Project", folder_key="/two/Project")
        pinned = SessionRow("done", "Pinned", session_id="pin", level=1, pinned=True)
        parent = SessionRow("done", "Parent", session_id="parent", level=1, is_parent=True)
        worker = SessionRow("working", "Worker", session_id="worker", level=2, is_subagent=True)
        done = SessionRow("done", "One", session_id="done-1", level=1)
        other_done = replace(done, title="Two", session_id="done-2")
        waiting = SessionRow("approval_required", "Approval", session_id="wait", level=1)
        items = (first, pinned, parent, worker, done, other_done, second, waiting)

        initial = fold_session_folders(items, set(), "ko")
        self.assertEqual([row.title for row in initial],
                         ["Project", "Pinned", "Parent", "서브 에이전트 1개", "완료 2개", "Project", "Approval"])
        self.assertEqual([row.summary for row in initial if row.state == "folder"],
                         ["작업 중 1 · 완료 4", "응답 필요 1"])
        closed = fold_session_folders(items, {("folder", first.folder_key)}, "ko")
        self.assertFalse(closed[0].expanded)
        self.assertEqual(closed[0].summary, initial[0].summary)
        self.assertEqual(closed[-1], waiting)
        self.assertEqual(folder_pages(closed, 1)[0], (closed[0],))

        opened = fold_session_folders(items, {("completed_group", first.folder_key)}, "ko")
        bucket = next(row for row in opened if row.state == "completed_group")
        self.assertIsInstance(bucket, FolderControl)
        self.assertTrue(bucket.expanded)
        page, = [page for page in folder_pages(opened, 1) if any(row.session_id == "done-1" for row in page)]
        self.assertEqual(page, (opened[0], bucket, replace(done, level=2)))
        self.assertEqual(items[4], done)


if __name__ == "__main__":
    unittest.main()
