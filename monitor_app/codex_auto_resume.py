"""Resume eligible Codex conversations once their observed quota resets."""
from __future__ import annotations

import logging
import os
import subprocess
from concurrent.futures import Executor
from pathlib import Path
from uuid import UUID

from monitor_app.app_storage import file_stamp
from monitor_app.cli_discovery import PROBE_ENV, cli_environment
from monitor_app.codex_app_server import UsageError, find_codex_executable
from monitor_app.codex_session_recovery import is_latest_quota_failure, resumable_codex_rollout
from monitor_app.codex_session_store import read_codex_data, record_timestamp
from monitor_app.monitor_preferences import load_preferences
from monitor_app.quota_auto_resume import RESUME_MESSAGE, QuotaAutoResume


def _paused_turn(session_id: str, entry: dict, since: float) -> str:
    try:
        if str(UUID(session_id)) != session_id:
            return ""
    except ValueError:
        return ""
    if (entry.get("state") != "idle" or entry.get("idle_reason") != "quota_exhausted"
            or not entry.get("turn_failed") or entry.get("subagent_parent") or entry.get("pending_requests")
            or entry.get("thread_source") not in (None, "", "user")
            or record_timestamp(entry.get("updated_at")) < since):
        return ""
    turn = entry.get("turn_id")
    return turn if isinstance(turn, str) and turn and len(turn) <= 128 else ""


def _resume_command(session_id: str) -> list[str] | None:
    try:
        executable = find_codex_executable()
    except (UsageError, OSError):
        return None
    if os.name == "nt" and Path(executable).suffix.lower() != ".exe":
        return None
    return [executable, "queue", "--thread", session_id, "--message", RESUME_MESSAGE, "--resume"]


def _queue_resume(command: list[str]) -> None:
    env = cli_environment()
    env.pop(PROBE_ENV, None)
    # Exit zero confirms enqueueing only. The next observed turn confirms that work started.
    try:
        process = subprocess.run(
            command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=12, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        logging.warning("CODEX_AUTO_RESUME_UNCONFIRMED")
    else:
        if process.returncode:
            logging.warning("CODEX_AUTO_RESUME_UNCONFIRMED code=%d", process.returncode)


class CodexAutoResume(QuotaAutoResume[tuple[list[str], str]]):
    """Verify a Codex rollout and enqueue one continuation for that conversation."""

    def __init__(self, status_path: Path, executor: Executor, *, codex_home: Path | None = None):
        super().__init__(status_path, executor, "codex")
        self.codex_home = codex_home or Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()

    paused_turn = staticmethod(_paused_turn)

    def _prepare(self, session_id: str, turn: str) -> tuple[list[str], str] | None:
        command = _resume_command(session_id)
        transcript = resumable_codex_rollout(self.codex_home, session_id) if command else ""
        return (command, transcript) if command and transcript else None

    def _send(self, target: tuple[list[str], str], session_id: str) -> None:
        _queue_resume(target[0])

    def _still_paused(self, session_id: str, turn: str, target: tuple[list[str], str], since: float) -> bool:
        if self._closing.is_set() or load_preferences().codex_auto_resume_since != since:
            return False
        _, transcript = target
        path = Path(transcript)
        before = file_stamp(path)
        entry = read_codex_data(self.status_path)["sessions"].get(session_id, {})
        if _paused_turn(session_id, entry, since) != turn or not is_latest_quota_failure(transcript, turn):
            return False
        current = read_codex_data(self.status_path)["sessions"].get(session_id, {})
        return (not self._closing.is_set() and _paused_turn(session_id, current, since) == turn
                and before == file_stamp(path))
