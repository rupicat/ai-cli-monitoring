"""Discover Claude turns missing from hook status using recent project transcripts."""
from __future__ import annotations

from pathlib import Path

from monitor_app.claude_session_metadata import read_claude_session_metadata
from monitor_app.claude_transcript import read_transcript_parent, read_transcript_state, transcript_interruption_at
from monitor_app.session_state import number_or_default


def discover(home: Path, since: float, known: dict, *, changed: set[Path] | None = None) -> dict:
    root = home / ".claude"
    if changed is None:
        paths = (root / "projects").glob("*/*.jsonl")
    else:
        paths = (p for p in changed if p.suffix == ".jsonl")
    recent = []
    for path in paths:
        try:
            modified = path.stat().st_mtime
        except FileNotFoundError:
            continue
        if modified >= since and not path.is_symlink():
            recent.append((modified, path))
    if not recent:
        return {}
    meta = read_claude_session_metadata(root / "sessions")
    found = {}
    for modified, path in sorted(recent, reverse=True)[:64]:
        sid = path.stem
        old = known.get(sid, {})
        previous = number_or_default(old.get("updated_at"))
        if modified < previous:
            continue
        transcript = str(path)
        live = read_transcript_state(transcript, sid)
        turn = live.turn
        if not turn:
            continue
        stopped = transcript_interruption_at(live, sid, turn.prompt_id, turn.started_at)
        failure = live.limit_failure if not stopped else None
        updated = stopped or (failure[1] if failure else turn.updated_at)
        if updated < since or updated <= previous:
            continue
        same = old.get("prompt_id") == turn.prompt_id or turn.started_at <= previous
        if same and (old.get("state") in ("done", "idle") or not (stopped or failure or turn.finished)):
            continue
        info = meta.get(sid, {})
        state = "idle" if stopped or failure else "done" if turn.finished else "working"
        cwd = turn.cwd or info.get("cwd") or old.get("cwd", "")
        entry = dict(state=state, updated_at=updated, started_at=old.get("started_at") or turn.started_at,
                     turn_started_at=turn.started_at, prompt_id=turn.prompt_id, prompt=turn.prompt,
                     transcript=transcript, unread_done=state == "done", name=info.get("name") or old.get("name", ""),
                     title=old.get("title") or Path(cwd).name, cwd=cwd, model=live.model, effort=live.effort,
                     reply_preview=turn.reply if state == "done" else "")
        if stopped:
            entry["interrupted"] = True
        if failure:
            entry["idle_reason"] = failure[0]
        parent = read_transcript_parent(old, sid, transcript, resolve=True)
        if parent:
            entry["subagent_parent"] = parent
        found[sid] = entry
    return found
