"""Read and cache Claude transcript details used to reconstruct session activity."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
import json
import os
from pathlib import Path
from threading import Lock
from typing import Any

from monitor_app.claude_limit import claude_limit_reason
from monitor_app.session_reply import make_reply_preview, make_start_preview
from monitor_app.session_state import clean_prompt

MODEL_SCAN_BYTES = 1024 * 1024  # 대화 기록 끝부분만 읽음(큰 파일도 빠르게)
_PARENT_HEADER_BYTES = 16 * 1024
_PARENT_CACHE_SIZE = 256
_parent_links: OrderedDict[tuple[str, str], str] = OrderedDict()
_parent_links_lock = Lock()


def _parent_from_header(header: object, session_id: str) -> str:
    if not isinstance(header, dict) or header.get("type") != "derived-from" or header.get("sessionId") != session_id:
        return ""
    sources = header.get("sessions")
    if not isinstance(sources, list):
        return ""

    parents = set()
    for source in sources:
        if (isinstance(source, dict) and source.get("type") == "claude_code_session"
                and source.get("via") == "launch" and source.get("started") == session_id):
            parent = source.get("id")
            if isinstance(parent, str) and parent and parent == parent.strip() and parent != session_id:
                parents.add(parent)
    return parents.pop() if len(parents) == 1 else ""


def read_transcript_parent(entry: dict[str, Any], session_id: str, transcript: str, *, resolve: bool) -> str | None:
    """Use the recorded launch relation, or look up the immutable transcript header once."""
    stored = entry.get("subagent_parent")
    if isinstance(stored, str) and stored != session_id and str(entry.get("transcript") or "") == transcript:
        return stored
    if not transcript:
        return None

    key = (transcript, session_id)
    with _parent_links_lock:
        cached = _parent_links.get(key)
        if cached is not None:
            _parent_links.move_to_end(key)
            return cached
    if not resolve:
        return None
    try:
        with open(transcript, "rb") as stream:
            raw = stream.readline(_PARENT_HEADER_BYTES + 1)
        parent = _parent_from_header(json.loads(raw), session_id) if len(raw) <= _PARENT_HEADER_BYTES else ""
    except (OSError, ValueError):
        return None  # A new transcript can still be empty or partially written.

    with _parent_links_lock:
        _parent_links[key] = parent
        _parent_links.move_to_end(key)
        if len(_parent_links) > _PARENT_CACHE_SIZE:
            _parent_links.popitem(last=False)
    return parent


@dataclass(frozen=True)
class TranscriptTurn:
    prompt_id: str
    started_at: float
    prompt: str
    start_preview: str
    finished: bool
    updated_at: float = 0.0
    reply: str = ""
    cwd: str = ""


@dataclass(frozen=True)
class TranscriptState:
    model: str = ""
    effort: str = ""
    interruption: tuple[str, str, float] | None = None
    turn: TranscriptTurn | None = None
    limit_failure: tuple[str, float] | None = None
    latest_work_at: float = 0.0


EMPTY_TRANSCRIPT = TranscriptState()
_TRANSCRIPT_CACHE_SIZE = 128
_transcript_turns: OrderedDict[tuple[str, str, int, int], tuple[tuple[int, int], TranscriptTurn]] = OrderedDict()
_transcript_turns_lock = Lock()


def read_transcript_model(transcript: Any) -> tuple[str, str]:
    """Read the latest model and effort from the end of this session's transcript."""
    info = read_transcript_state(transcript)
    return info.model, info.effort


def read_transcript_state(transcript: Any, session_id: str = "") -> TranscriptState:
    if not isinstance(transcript, str) or not transcript:
        return EMPTY_TRANSCRIPT
    try:
        info = Path(transcript).stat()
        stamp = info.st_mtime_ns, info.st_size
        state = _read_transcript_state(transcript, (*stamp, info.st_dev, info.st_ino), session_id)
    except OSError:
        return EMPTY_TRANSCRIPT
    if not session_id:
        return state

    # A bounded scan can lose the prompt boundary after a large tool result.
    # Keep an observed turn for this transcript while the file is only growing.
    key = transcript, session_id, info.st_dev, info.st_ino
    turn = state.turn
    with _transcript_turns_lock:
        cached = _transcript_turns.get(key)
        if cached:
            previous_stamp, previous = cached
            if stamp[0] < previous_stamp[0]:
                return state
            if stamp == previous_stamp or stamp[1] > previous_stamp[1]:
                if turn is None:
                    turn = previous
                elif turn.prompt_id == previous.prompt_id and previous.start_preview:
                    turn = replace(turn, start_preview=previous.start_preview)
        if turn is None:
            _transcript_turns.pop(key, None)
        else:
            _transcript_turns[key] = stamp, turn
            _transcript_turns.move_to_end(key)
            if len(_transcript_turns) > _TRANSCRIPT_CACHE_SIZE:
                _transcript_turns.popitem(last=False)
    return replace(state, turn=turn)


def _record_time(record: dict[str, Any]) -> float:
    stamp = record.get("timestamp")
    if not isinstance(stamp, str):
        return 0.0
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        return parsed.timestamp() if parsed.tzinfo is not None else 0.0
    except (ValueError, OSError, OverflowError):
        return 0.0


def _read_interruption(record: dict[str, Any]) -> tuple[str, str, float] | None:
    if record.get("type") != "user" or record.get("rowSource") != "harness" or record.get("isSidechain"):
        return None
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        content = content[0].get("text") if content[0].get("type") == "text" else None
    if content not in ("[Request interrupted by user]", "[Request interrupted by user for tool use]"):
        return None
    stopped_at = _record_time(record)
    session_id = record.get("sessionId")
    if not stopped_at or not isinstance(session_id, str) or not session_id:
        return None
    prompt_id = record.get("promptId")
    return session_id, prompt_id if isinstance(prompt_id, str) else "", stopped_at


def _public_message(record: dict, session_id: str, role: str) -> dict:
    if (not session_id or record.get("sessionId") != session_id or record.get("isSidechain")
            or record.get("isMeta") or record.get("isVisibleInTranscriptOnly") or record.get("isCompactSummary")):
        return {}
    message = record.get("message")
    return message if isinstance(message, dict) and message.get("role") == role else {}


def _user_prompt(record: dict, session_id: str) -> str | None:
    if record.get("rowSource") not in (None, "local", "recorded"):
        return None
    message = _public_message(record, session_id, "user")
    content = message.get("content")
    if isinstance(content, list):
        blocks = [block for block in content if isinstance(block, dict)]
        if not blocks or any(block.get("type") not in ("text", "image", "document") for block in blocks):
            return None
        content = next((block["text"] for block in blocks if isinstance(block.get("text"), str)), "")
    elif not isinstance(content, str) or not content.strip():
        return None
    # Claude writes built-in command text and output as user rows, even on exit.
    # A plain slash prompt can still invoke a skill that performs real work.
    if content.lstrip().startswith(("<command-name>", "<local-command-caveat>",
                                    "<local-command-stdout>", "<local-command-stderr>")):
        return None
    return content


def _user_turn(record: dict, content: str, start_preview: str, finished: bool) -> TranscriptTurn | None:
    prompt_id = record.get("promptId")
    started_at = _record_time(record)
    if not started_at or not isinstance(prompt_id, str) or not prompt_id:
        return None
    return TranscriptTurn(prompt_id, started_at, clean_prompt({"prompt": content}), start_preview, finished)


def _starting_reply(message: dict) -> str:
    if message.get("stop_reason") != "tool_use":
        return ""
    blocks = message.get("content")
    if not isinstance(blocks, list):
        return ""
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            if preview := make_start_preview(block.get("text")):
                return preview
    return ""


@lru_cache(maxsize=128)
def _read_transcript_state(transcript: str, _stamp: tuple[int, int, int, int], session_id: str) -> TranscriptState:
    with open(transcript, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - MODEL_SCAN_BYTES))
        chunk = fh.read(MODEL_SCAN_BYTES)
    request = assistant = ("", "")
    interruption = turn = limit_failure = None
    check_limit = bool(session_id)
    newer_request = False
    finished = None
    updated_at = latest_work_at = 0.0
    reply = start_preview = ""
    for raw in reversed(chunk.split(b"\n")):
        header = raw[:200]
        may_interrupt = b"[Request interrupted by user" in raw and not newer_request and interruption is None
        if not (b'"api-request"' in header or b'"assistant"' in header or b'"user"' in header or may_interrupt):
            continue
        try:
            record = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        kind = record.get("type")
        if kind == "api-request":
            newer_request = True
            check_limit = False
            if record.get("sessionId") == session_id:
                latest_work_at = max(latest_work_at, _record_time(record))
            params = record.get("params")
            if not request[0] and isinstance(params, dict) and isinstance(model := params.get("model"), str) and model.strip():
                config = params.get("output_config")
                effort = config.get("effort") if isinstance(config, dict) else ""
                request = model.strip(), effort.strip() if isinstance(effort, str) else ""
        elif kind == "assistant":
            message = record.get("message")
            model = message.get("model") if isinstance(message, dict) else None
            if not assistant[0] and isinstance(model, str) and model.strip() and not model.startswith("<"):
                effort = record.get("effort")
                assistant = model.strip(), effort.strip() if isinstance(effort, str) else ""
            public = _public_message(record, session_id, "assistant")
            if public and record.get("isApiErrorMessage") is True:
                if check_limit:
                    blocks = public.get("content")
                    messages = ([block.get("text") for block in blocks if isinstance(block, dict)]
                                if isinstance(blocks, list) else [blocks])
                    failed_at = _record_time(record)
                    if failed_at and (reason := claude_limit_reason(record.get("error"), *messages)):
                        limit_failure = reason, failed_at
                    check_limit = False
                if finished is None:
                    finished = False
                continue
            if public:
                check_limit = False
                latest_work_at = max(latest_work_at, _record_time(record))
            if public and not updated_at:
                updated_at = _record_time(record)
            if finished is None and public.get("stop_reason") in ("tool_use", "end_turn"):
                finished = public["stop_reason"] == "end_turn"
                if finished:
                    blocks = public.get("content")
                    if isinstance(blocks, list):
                        blocks = " ".join(b["text"] for b in blocks if isinstance(b, dict)
                                          and b.get("type") == "text" and isinstance(b.get("text"), str))
                    reply = make_reply_preview(blocks)
            start_preview = _starting_reply(public) or start_preview
        elif kind == "user":
            if may_interrupt:
                interruption = _read_interruption(record)
            content = _user_prompt(record, session_id)
            if content is not None:
                check_limit = False  # errors before this prompt cannot describe it
                latest_work_at = max(latest_work_at, _record_time(record))
                if record.get("rowSource") != "recorded":
                    turn = _user_turn(record, content, start_preview, bool(finished))
            if turn is not None:
                turn = replace(turn, updated_at=max(updated_at, turn.started_at),
                               reply=reply, cwd=str(record.get("cwd") or ""))
                break
        if not session_id and request[0]:
            break
    model_info = request if request[0] else assistant
    return TranscriptState(*model_info, interruption, turn, limit_failure, latest_work_at)


def transcript_interruption_at(
    transcript: TranscriptState, session_id: str, prompt_id: Any, updated_at: float,
) -> float | None:
    if transcript.interruption is None:
        return None
    stopped_session, stopped_prompt, stopped_at = transcript.interruption
    same_turn = stopped_prompt == prompt_id if stopped_prompt and prompt_id else stopped_at >= updated_at
    return stopped_at if stopped_session == session_id and same_turn else None
