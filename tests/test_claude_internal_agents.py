"""Verify in-process Claude children through the normal status summary."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from monitor_app.claude_status import read_claude_status
from monitor_app.session_state import SUBAGENT_COMPLETION_SECONDS, WORKING_STALE_SECONDS


NOW = 1_800_000_000


def _write(path, payload, modified=NOW):
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    os.utime(path, (modified, modified))


def _parent(tmp_path, *, state="idle", name="Main"):
    transcript = tmp_path / "main.jsonl"
    transcript.touch()
    folder = tmp_path / "main" / "subagents"
    folder.mkdir(parents=True)
    status_file = tmp_path / "status.json"
    _write(status_file, {"sessions": {"main": {
        "state": state, "unread_done": state == "done", "name": name, "transcript": str(transcript),
        "updated_at": NOW - 5,
    }}, "last_completed_at": NOW - 5})
    return folder, status_file


def _children(status):
    return {row.session_id.rsplit(":", 1)[-1]: row for row in status.items if row.is_internal}


class ClaudeInternalAgentTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp_path = Path(temporary.name)

    def test_internal_child_updates_without_parent_hooks_or_service_totals(self):
        tmp_path = self.tmp_path
        folder, status_file = _parent(tmp_path, state="done")
        meta = folder / "agent-a123.meta.json"
        record = {"description": "Inspect load", "model": "claude-opus-5-5"}
        _write(meta, record, NOW - 2)

        result = read_claude_status(status_file, now=NOW)
        child = _children(result)["a123"]
        parent = next(row for row in result.items if row.session_id == "main")
        assert parent.is_parent and child.is_subagent and child.level == parent.level + 1
        assert (child.state, child.title, child.model) == ("working", "Inspect load", "Opus 5.5")
        assert (result.working_count, result.unread_done_count, result.last_completed_at) == (0, 1, NOW - 5)

        _write(meta, {**record, "finished": True})
        completed = read_claude_status(status_file, now=NOW)
        assert _children(completed)["a123"].state == "done"
        assert (completed.working_count, completed.unread_done_count, completed.last_completed_at) == (0, 1, NOW - 5)
        assert not _children(read_claude_status(status_file, now=NOW, resolve_transcripts=False))
        boundary = NOW + SUBAGENT_COMPLETION_SECONDS
        assert "a123" in _children(read_claude_status(status_file, now=boundary - 1))
        assert not _children(read_claude_status(status_file, now=boundary))


    def test_internal_child_interruption_requires_its_own_harness_record(self):
        tmp_path = self.tmp_path
        folder, status_file = _parent(tmp_path, name="[PM] Main")
        _write(folder / "agent-a123.meta.json", {"agentType": "Explore"}, NOW - 10)
        _write(folder / "agent-a456.meta.json", {"description": "Other work"}, NOW - 7)
        cancel = {
            "type": "user", "sessionId": "main", "agentId": "a123", "isSidechain": True,
            "rowSource": "harness", "timestamp": "2027-01-15T08:00:00Z",
            "message": {"role": "user", "content": [{"type": "text", "text": "[Request interrupted by user]"}]},
        }
        # TaskStop emits its child marker without rowSource in observed Claude Code records.
        cancel.pop("rowSource")
        _write(folder / "agent-a123.jsonl", cancel, NOW - 4)
        _write(folder / "agent-a456.jsonl", {**cancel, "rowSource": "recorded", "agentId": "a456"}, NOW - 3)

        children = _children(read_claude_status(status_file, now=NOW))
        assert children["a123"].state == "idle" and children["a123"].interrupted
        assert children["a456"].state == "working" and not children["a456"].interrupted

        boundary = NOW + SUBAGENT_COMPLETION_SECONDS
        assert _children(read_claude_status(status_file, now=boundary - 1))["a123"].interrupted
        assert "a123" not in _children(read_claude_status(status_file, now=boundary))
        assert _children(read_claude_status(status_file, now=boundary))["a456"].state == "working"
        old = _children(read_claude_status(status_file, now=NOW + WORKING_STALE_SECONDS, pinned=("main",)))
        assert old["a456"].state == "idle" and not old["a456"].interrupted


    def test_only_working_child_can_restore_inactive_parents_visibility(self):
        tmp_path = self.tmp_path
        folder, status_file = _parent(tmp_path)
        meta = folder / "agent-a123.meta.json"
        _write(meta, {"description": "Still working"}, NOW - 2)

        result = read_claude_status(status_file, now=NOW)
        assert [row.state for row in result.items] == ["folder", "idle", "working"]
        assert result.working_count == 0
        _write(meta, {"description": "Still working", "finished": True})
        assert not read_claude_status(status_file, now=NOW).items

    def test_parent_task_stop_before_child_writes_its_own_transcript(self):
        folder, status_file = _parent(self.tmp_path, name="[PM] Main")
        _write(folder / "agent-a123.meta.json", {"agentType": "Explore"}, NOW - 10)
        _write(folder / "agent-a456.meta.json", {"agentType": "Explore"}, NOW - 10)
        context = {"sessionId": "main", "isSidechain": False,
                   "timestamp": datetime.fromtimestamp(NOW - 5, timezone.utc).isoformat()}

        def stop_records(task_id, reply_id):
            tool_id = f"tool-{task_id}"
            return [
                {**context, "type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": tool_id, "name": "TaskStop", "input": {"task_id": task_id}},
                ]}},
                {**context, "type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": f"tool-{reply_id}"},
                ]}, "toolUseResult": {"task_id": task_id, "task_type": "local_agent", "command": "Explore",
                                     "message": f"Successfully stopped task: {task_id} (Explore)"}},
            ]

        records = stop_records("a123", "a123") + stop_records("a456", "unrelated")
        (self.tmp_path / "main.jsonl").write_text(
            "\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8",
        )
        children = _children(read_claude_status(status_file, now=NOW))
        assert children["a123"].state == "idle" and children["a123"].interrupted
        assert children["a456"].state == "working" and not children["a456"].interrupted
