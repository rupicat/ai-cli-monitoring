"""Read Claude Code's in-process subagents from a known parent transcript directory."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
from heapq import nlargest
import json
import os
from pathlib import Path
import re
from stat import S_ISDIR, S_ISREG

from monitor_app.session_state import SESSION_TTL_SECONDS, WORKING_STALE_SECONDS


INTERNAL_AGENT_PARENT_LIMIT = 32
_CHILD_LIMIT = 32
_METADATA_BYTES = 64 * 1024
_HEAD_BYTES = 64 * 1024
_TAIL_BYTES = 320 * 1024
_AGENT_FILE = re.compile(r"agent-([A-Za-z0-9_-]{1,80})(?:\.meta\.json|\.jsonl)")
_INTERRUPT_TEXT = frozenset({
    "[Request interrupted by user]",
    "[Request interrupted by user for tool use]",
})


@dataclass(frozen=True)
class ClaudeInternalAgent:
    """One recorded child of an in-process Claude Code session."""

    agent_id: str
    title: str
    state: str
    model: str
    effort: str
    updated_at: float
    started_at: float
    interrupted: bool = False


def _stat(path: Path, expected_mode) -> os.stat_result | None:
    try:
        info = path.lstat()
    except OSError:
        return None
    return info if expected_mode(info.st_mode) else None


def _stamp(info: os.stat_result | None) -> tuple[int, int, int] | None:
    return (info.st_mtime_ns, info.st_size, info.st_ino) if info is not None else None


@lru_cache(maxsize=64)
def _recent_agent_ids(folder: Path, _directory_stamp: tuple[int, int, int]) -> tuple[str, ...]:
    """Index a known parent's directory again only when its entries change."""
    modified: dict[str, float] = {}
    with os.scandir(folder) as entries:
        for entry in entries:
            match = _AGENT_FILE.fullmatch(entry.name)
            if match is None:
                continue
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if S_ISREG(info.st_mode):
                agent_id = match[1]
                modified[agent_id] = max(modified.get(agent_id, 0), info.st_mtime)
    return tuple(nlargest(_CHILD_LIMIT, modified, key=lambda agent_id: (modified[agent_id], agent_id)))


def _json(raw: bytes) -> dict:
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _text(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _timestamp(record: dict) -> float:
    value = record.get("timestamp")
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return stamp.timestamp() if stamp.tzinfo is not None else 0.0
        except (ValueError, OSError, OverflowError):
            pass
    return 0.0


def _own_record(record: dict, parent_id: str, agent_id: str) -> bool:
    return (record.get("sessionId") == parent_id and record.get("agentId") == agent_id
            and record.get("isSidechain") is True)


def _is_interruption(record: dict) -> bool:
    source = record.get("rowSource")
    if record.get("type") != "user" or source not in (None, "harness"):
        return False
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return False
    content = message.get("content")
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        block = content[0]
        content = block.get("text") if block.get("type") == "text" else None
    elif source != "harness":
        return False
    return isinstance(content, str) and content in _INTERRUPT_TEXT


def _transcript_details(path: Path, parent_id: str, agent_id: str) -> tuple[bool, float, str, str, float]:
    try:
        with path.open("rb") as stream:
            header = _json(stream.readline(_HEAD_BYTES + 1))
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - _TAIL_BYTES))
            tail = stream.read(_TAIL_BYTES)
    except OSError:
        return False, 0.0, "", "", 0.0

    verified = _own_record(header, parent_id, agent_id)
    started_at = _timestamp(header) if verified else 0.0
    model = effort = ""
    interrupted_at = 0.0
    for raw in reversed(tail.split(b"\n")):
        if b'"agentId"' not in raw or b'"isSidechain"' not in raw:
            continue
        record = _json(raw)
        if not _own_record(record, parent_id, agent_id):
            continue
        verified = True
        if _is_interruption(record):
            interrupted_at = max(interrupted_at, _timestamp(record))
            continue
        message = record.get("message")
        if isinstance(message, dict):
            # A new child request supersedes a cancellation from an earlier request.
            if record.get("type") == "user" and (
                record.get("rowSource") == "recorded" or isinstance(message.get("content"), str)
            ):
                break
            if record.get("type") == "assistant" and not model:
                candidate = _text(message.get("model"), 64)
                if candidate and not candidate.startswith("<"):
                    model, effort = candidate, _text(record.get("effort"), 16)
    return verified, started_at, model, effort, interrupted_at


@lru_cache(maxsize=512)
def _read_agent(folder: Path, parent_id: str, agent_id: str,
                meta_stamp: tuple[int, int, int] | None,
                transcript_stamp: tuple[int, int, int] | None) -> ClaudeInternalAgent | None:
    meta = {}
    if meta_stamp is not None:
        try:
            with (folder / f"agent-{agent_id}.meta.json").open("rb") as stream:
                meta = _json(stream.read(_METADATA_BYTES + 1))
        except OSError:
            pass
    title = _text(meta.get("description"), 100) or _text(meta.get("agentType"), 48)

    verified, started_at, model, effort, interrupted_at = False, 0.0, "", "", 0.0
    if transcript_stamp is not None:
        verified, started_at, model, effort, interrupted_at = _transcript_details(
            folder / f"agent-{agent_id}.jsonl", parent_id, agent_id,
        )
    if not title and not verified:
        return None
    updated_at = max(stamp[0] for stamp in (meta_stamp, transcript_stamp) if stamp is not None) / 1_000_000_000
    if interrupted_at:
        state, updated_at = "idle", interrupted_at
    elif meta_stamp is not None and meta.get("finished") is True:
        state, updated_at = "done", meta_stamp[0] / 1_000_000_000
    else:
        state = "working"
    return ClaudeInternalAgent(
        agent_id, title or f"agent-{agent_id}", state, model or _text(meta.get("model"), 64),
        effort, updated_at, started_at or updated_at, bool(interrupted_at),
    )


@lru_cache(maxsize=64)
def _parent_task_stops(path: Path, parent_id: str, _file_stamp: tuple[int, int, int]) -> dict[str, float]:
    """Recover a successful TaskStop even when the child's log hasn't started."""
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - _TAIL_BYTES))
            tail = stream.read(_TAIL_BYTES)
    except OSError:
        return {}

    results: dict[str, tuple[str, float]] = {}
    stopped: dict[str, float] = {}
    for raw in reversed(tail.split(b"\n")):
        if b'"TaskStop"' not in raw and b'"task_type"' not in raw:
            continue
        record = _json(raw)
        message = record.get("message")
        if (record.get("sessionId") != parent_id or record.get("isSidechain") is not False
                or not isinstance(message, dict) or not isinstance(message.get("content"), list)):
            continue
        if record.get("type") == message.get("role") == "user":
            result = record.get("toolUseResult")
            if not isinstance(result, dict) or result.get("task_type") != "local_agent":
                continue
            task_id, command = result.get("task_id"), result.get("command")
            when = _timestamp(record)
            if (not isinstance(task_id, str) or not isinstance(command, str) or not when
                    or result.get("message") != f"Successfully stopped task: {task_id} ({command})"):
                continue
            for block in message["content"]:
                if (isinstance(block, dict) and block.get("type") == "tool_result" and not block.get("is_error")
                        and isinstance(tool_id := block.get("tool_use_id"), str)):
                    results[tool_id] = task_id, when
        elif record.get("type") == message.get("role") == "assistant":
            for block in message["content"]:
                if (not isinstance(block, dict) or block.get("type") != "tool_use" or block.get("name") != "TaskStop"
                        or not isinstance(tool_id := block.get("id"), str)):
                    continue
                result = results.pop(tool_id, None)
                args = block.get("input")
                if result and isinstance(args, dict) and args.get("task_id") == result[0]:
                    stopped[result[0]] = max(result[1], stopped.get(result[0], 0))
    return stopped


def read_internal_subagents(parent_id: str, transcript: str, *, now: float) -> tuple[ClaudeInternalAgent, ...]:
    """Read recent sidechains for this parent only, with bounded file reads."""
    path = Path(transcript)
    if path.suffix != ".jsonl" or path.stem != parent_id:
        return ()
    parent = path.with_suffix("")
    if parent.is_symlink():
        return ()
    folder = parent / "subagents"
    folder_stamp = _stamp(_stat(folder, S_ISDIR))
    if folder_stamp is None:
        return ()
    try:
        agent_ids = _recent_agent_ids(folder, folder_stamp)
    except OSError:
        return ()

    children = []
    for agent_id in agent_ids:
        meta = _stat(folder / f"agent-{agent_id}.meta.json", S_ISREG)
        sidechain = _stat(folder / f"agent-{agent_id}.jsonl", S_ISREG)
        newest = max((info.st_mtime for info in (meta, sidechain) if info is not None), default=0.0)
        if not newest or now - newest > SESSION_TTL_SECONDS:
            continue
        child = _read_agent(folder, parent_id, agent_id, _stamp(meta), _stamp(sidechain))
        if child is not None:
            children.append(child)

    if not any(child.state == "working" for child in children):
        return tuple(children)
    parent_stamp = _stamp(_stat(path, S_ISREG))
    stopped = _parent_task_stops(path, parent_id, parent_stamp) if parent_stamp is not None else {}
    for index, child in enumerate(children):
        if child.state != "working":
            continue
        stopped_at = stopped.get(child.agent_id, 0)
        if stopped_at and stopped_at >= child.started_at:
            children[index] = replace(child, state="idle", interrupted=True,
                                      updated_at=stopped_at)
        elif now - child.updated_at > WORKING_STALE_SECONDS:
            children[index] = replace(child, state="idle")
    return tuple(children)
