"""Verify and resume Gemini CLI conversations that stopped at an Antigravity quota."""
from __future__ import annotations

from concurrent.futures import Executor
import logging
import os
import signal
from pathlib import Path
import subprocess
import time
from uuid import UUID

from monitor_app.antigravity_session_recovery import antigravity_quota_pause
from monitor_app.antigravity_cli import find_agy_executable, launch_agy
from monitor_app.cli_discovery import PROBE_ENV, cli_environment
from monitor_app.monitor_preferences import load_preferences
from monitor_app.quota_auto_resume import RESUME_MESSAGE, QuotaAutoResume

PRINT_TIMEOUT = 300


class AntigravityAutoResume(QuotaAutoResume[tuple[Path, str, str]]):
    """Send one guarded continuation to an eligible existing CLI conversation."""

    def __init__(self, status_path: Path, executor: Executor, *, cli_home: Path | None = None):
        super().__init__(status_path, executor, "antigravity")
        self.cli_home = cli_home or Path.home() / ".gemini" / "antigravity-cli"

    def paused_turn(self, session_id: str, entry: dict, since: float) -> str:
        try:
            if str(UUID(session_id)) != session_id:
                return ""
        except ValueError:
            return ""
        step = entry.get("turn_input_step")
        if (entry.get("summary_source") != "cli" or entry.get("parent_id") or entry.get("interrupted")
                or entry.get("state") != "idle" or entry.get("termination_reason") != "ERROR"
                or entry.get("idle_reason") != "quota_exhausted" or self.pause_time(entry) < since
                or type(step) is not int or step < 0 or not str(entry.get("model", "")).startswith("gemini-")):
            return ""
        return str(step)

    def _verify(self, session_id: str, turn: str, since: float) -> tuple[Path, str] | None:
        entry = self.read_sessions().get(session_id, {})
        if not isinstance(entry, dict) or self.paused_turn(session_id, entry, since) != turn:
            return None
        return antigravity_quota_pause(
            self.cli_home, session_id, int(turn), str(entry.get("workspace") or ""),
            str(entry.get("quota_failure_model") or ""),
        )

    def _prepare(self, session_id: str, turn: str) -> tuple[Path, str, str] | None:
        executable = find_agy_executable(cli_environment())
        verified = self._verify(session_id, turn, 0) if executable else None
        return (*verified, executable) if verified and executable else None

    def _still_paused(self, session_id: str, turn: str, target: tuple[Path, str, str], since: float) -> bool:
        if self._closing.is_set() or load_preferences().antigravity_auto_resume_since != since:
            return False
        if self._verify(session_id, turn, since) != target[:2] or self._closing.is_set():
            return False
        current = self.read_sessions().get(session_id, {})
        return isinstance(current, dict) and self.paused_turn(session_id, current, since) == turn

    def _send(self, target: tuple[Path, str, str], session_id: str) -> None:
        workspace, model, executable = target
        env = {**cli_environment(), "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
        env.pop(PROBE_ENV, None)
        command = [
            executable, "--conversation", session_id, "--model", model,
            "--sandbox", "--settings", '{"agentMode":"default"}',
            "--print-timeout", f"{PRINT_TIMEOUT}s", "--print", RESUME_MESSAGE,
        ]
        try:
            process = launch_agy(command, str(workspace), env, stdout=subprocess.DEVNULL)
        except OSError:
            logging.warning("ANTIGRAVITY_AUTO_RESUME_UNCONFIRMED")
            return

        deadline = time.monotonic() + PRINT_TIMEOUT + 5
        try:
            while not self._closing.is_set() and time.monotonic() < deadline:
                try:
                    if process.wait(timeout=.5):
                        logging.warning("ANTIGRAVITY_AUTO_RESUME_UNCONFIRMED code=%d", process.returncode)
                    return
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                try:
                    if os.name == "nt":
                        process.kill()
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                logging.warning("ANTIGRAVITY_AUTO_RESUME_UNCONFIRMED")
