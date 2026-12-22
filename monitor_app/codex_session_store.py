"""Maintain the monitor's persisted Codex session records."""
from __future__ import annotations

import math
import ntpath
import os
from pathlib import Path
import re
from typing import Any

from monitor_app.app_storage import data_directory
from monitor_app.session_state import (
    SESSION_TTL_SECONDS, SUBAGENT_COMPLETION_SECONDS, acknowledge_completion, clean_prompt, prune_sessions_by_age,
)
from monitor_app.status_store import load_status_strict, save_status_data, status_file_lock

SESSION_TTL = SESSION_TTL_SECONDS
ATTACHMENT_HEADER = "# Files mentioned by the user:"
_WORKSPACE_INTRO = re.compile(r"^작업 폴더는 [^\r\n]+? 프로젝트예요\.[ \t]*(?:\r?\n|[ \t]+)")
_TASK_HEADING = re.compile(r"(?m)^[ \t]*\[할 일\][ \t]*(?:\r?$|[ \t]+)")
APP_GENERATED_PREVIEW = "This is an app-generated reque"


def codex_status_path() -> Path:
    return data_directory() / "codex-status.json"


def read_codex_data(path: Path, *, attempts: int = 1) -> dict:
    return load_status_strict(path, attempts=attempts, require_sessions=True)


def record_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def record_timestamp(value: object) -> float:
    if isinstance(value, (int, float)) and math.isfinite(value):
        return float(value)
    return 0.0


def retain_codex_session(entry: object, now: float) -> bool:
    return isinstance(entry, dict) and now - record_timestamp(entry.get("updated_at")) <= SESSION_TTL


def prune_codex_sessions(sessions: dict, now: float, *, pinned: tuple[str, ...] = ()) -> dict[str, dict]:
    return prune_sessions_by_age(sessions, now, pinned=pinned, parent_key="subagent_parent")


def record_model_effort(entry: dict[str, Any]) -> tuple[str, str]:
    """Return the model with the effort recorded for that same model."""
    model = record_text(entry.get("model"))
    effort = record_text(entry.get("reasoning_effort"))
    if model and effort and model == record_text(entry.get("reasoning_effort_model")):
        return model, effort
    cli_effort = record_text(entry.get("exec_reasoning_effort"))
    if model and cli_effort and model == record_text(entry.get("exec_reasoning_effort_model")):
        return model, cli_effort
    return model, ""


def is_background_request(entry: dict[str, Any]) -> bool:
    if record_text(entry.get("name")) or record_text(entry.get("transcript")):
        return False
    prompt = record_text(entry.get("prompt"))
    if prompt.startswith(APP_GENERATED_PREVIEW):
        return True
    if (not prompt.startswith("## Memory Writing Agent: Phase")
            or record_text(entry.get("thread_source")) or record_text(entry.get("subagent_parent"))):
        return False
    # The internal memory session has no recorded transcript or thread source.
    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return ntpath.normcase(ntpath.normpath(record_text(entry.get("cwd")))) == ntpath.normcase(
        ntpath.normpath(str(codex_home / "memories")))


def codex_prompt_preview(payload: dict) -> str:
    prompt = record_text(payload.get("prompt"))
    if prompt.startswith(ATTACHMENT_HEADER):
        _, marker, request = prompt.partition("\n## My request:")
        if marker:
            prompt = request.lstrip()
    if _WORKSPACE_INTRO.match(prompt) and (heading := _TASK_HEADING.search(prompt)):
        prompt = prompt[heading.end():].lstrip() or prompt
    return clean_prompt({"prompt": prompt})


def acknowledge_codex_status(
    path: Path, *, session_id: str | None, through: float, subagents: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    with status_file_lock(path, timeout=0.04):
        data = read_codex_data(path)
        changed = acknowledge_completion(data["sessions"], session_id, through)
        if session_id is None and through > record_timestamp(data.get("subagent_acknowledged_through")):
            data["subagent_acknowledged_through"] = through
            changed = True
        child = (subagents or {}).get(session_id) if session_id is not None else None
        if child and child.get("state") == "done":
            completed_at = record_timestamp(child.get("updated_at"))
            marks = data.get("subagent_acknowledged_at")
            marks = marks if isinstance(marks, dict) else {}
            if record_timestamp(marks.get(session_id)) < completed_at <= through:
                # An older completion can no longer appear, even when its session is pinned.
                cutoff = through - SUBAGENT_COMPLETION_SECONDS
                data["subagent_acknowledged_at"] = {sid: at for sid, at in marks.items() if record_timestamp(at) >= cutoff}
                data["subagent_acknowledged_at"][session_id] = completed_at
                changed = True
        if changed:
            save_status_data(data, path)
        return data
