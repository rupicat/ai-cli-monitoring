"""Check that recorded Claude launch ancestry survives hook and background reads."""

from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from monitor_app.claude_status import acknowledge_claude_status, read_claude_status, record_hook_event
from monitor_app.status_store import save_status_data


def launch_header(child, parent, **source_fields):
    source = {"type": "claude_code_session", "via": "launch", "id": parent, "started": child}
    source.update(source_fields)
    return {"type": "derived-from", "sessionId": child, "sessions": [source]}


class ClaudeSessionLinksTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "claude-status.json"

    def save_header(self, transcript, header):
        transcript.write_text(json.dumps(header) + "\n", encoding="utf-8")

    def hook(self, session_id, event, now, **fields):
        return record_hook_event(
            {"session_id": session_id, "hook_event_name": event, "cwd": str(self.path.parent), **fields},
            path=self.path, now=now,
        )

    def rows(self, *, resolve=True, pinned=()):
        status = read_claude_status(self.path, now=140, resolve_transcripts=resolve, pinned=pinned)
        return [(row.session_id, row.state, row.level) for row in status.items if row.session_id]

    def test_stores_launch_parent_after_transcript_creation_and_preserves_pinned_child(self):
        self.hook("parent", "Stop", 100, session_title="Opus High")
        acknowledge_claude_status(self.path, session_id="parent", through=100, now=101)
        self.hook("peer", "UserPromptSubmit", 105, session_title="Independent")
        transcript = self.path.with_name("child.jsonl")
        first = self.hook("child", "UserPromptSubmit", 110, transcript_path=str(transcript))
        self.assertNotIn("subagent_parent", first["sessions"]["child"])

        self.save_header(transcript, launch_header("child", "parent"))
        completed = self.hook("child", "Stop", 120)
        self.assertEqual(completed["sessions"]["child"]["subagent_parent"], "parent")
        pinned = ("child", "peer")
        self.assertEqual(self.rows(resolve=False, pinned=pinned),
                         [("peer", "working", 1), ("parent", "idle", 1), ("child", "done", 2)])

        acknowledge_claude_status(self.path, session_id="child", through=120, now=130)
        self.assertEqual(self.rows(resolve=False, pinned=pinned),
                         [("peer", "working", 1), ("parent", "idle", 1), ("child", "idle", 2)])

    def test_background_read_links_only_verified_launches_in_existing_data(self):
        verified = launch_header("child", "parent")
        mismatched_header = launch_header("other-session", "parent")
        ambiguous = launch_header("ambiguous", "parent")
        ambiguous["sessions"] += launch_header("ambiguous", "peer")["sessions"]
        transcript_headers = {
            "child": verified,
            "fork": launch_header("fork", "parent", via="fork"),
            "wrong_session": mismatched_header,
            "wrong_child": launch_header("wrong_child", "parent", started="other-session"),
            "self": launch_header("self", "self"),
            "ambiguous": ambiguous,
        }
        entries = {
            sid: {"cwd": str(self.path.parent), "title": "Project", "name": sid, "state": "done",
                  "updated_at": 110 + index, "started_at": 100 + index, "effort": "medium",
                  "unread_done": sid != "parent"}
            for index, sid in enumerate(("parent", "peer", *transcript_headers))
        }
        for sid, header in transcript_headers.items():
            transcript = self.path.with_name(f"{sid}.jsonl")
            self.save_header(transcript, header)
            entries[sid]["transcript"] = str(transcript)
        save_status_data({"sessions": entries}, self.path)

        streams = []

        @contextmanager
        def record_reads(*args):
            with open(*args) as stream:
                tracked = Mock(wraps=stream)
                streams.append(tracked)
                yield tracked

        with patch("monitor_app.claude_transcript.open", side_effect=record_reads, create=True) as read:
            self.assertNotIn(("child", "done", 2), self.rows(resolve=False))
            read.assert_not_called()
            resolved = self.rows()
            self.assertEqual(sum(handle.readline.called for handle in streams), len(transcript_headers))
            self.assertEqual(sum(handle.read.called for handle in streams), len(transcript_headers))
            read.reset_mock()
            streams.clear()
            self.assertEqual(self.rows(resolve=False), resolved)
            self.assertEqual(self.rows(), resolved)
            read.assert_not_called()

            with self.path.with_name("child.jsonl").open("a", encoding="utf-8") as transcript:
                transcript.write('{}\n')
            self.assertEqual(self.rows(), resolved)
            self.assertEqual(sum(handle.read.called for handle in streams), 1)
            self.assertFalse(any(handle.readline.called for handle in streams))

        levels = {sid: level for sid, _state, level in resolved}
        self.assertEqual(levels, {sid: 2 if sid == "child" else 1 for sid in entries})
        self.assertEqual(resolved[:2], [("parent", "idle", 1), ("child", "done", 2)])
        status = read_claude_status(self.path, now=140)
        self.assertEqual([row.session_id for row in status.items if row.is_subsession], ["child"])


if __name__ == "__main__":
    unittest.main()
