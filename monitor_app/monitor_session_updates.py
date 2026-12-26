"""Keep the monitor's session snapshots current."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from monitor_app import claude_status as cs
from monitor_app import codex_status as gs
from monitor_app.antigravity_auto_resume import AntigravityAutoResume
from monitor_app.app_storage import file_stamp
from monitor_app.background_status_read import BackgroundStatusRead
from monitor_app.claude_session_metadata import claude_live_sessions_path
from monitor_app.codex_auto_resume import CodexAutoResume
from monitor_app.codex_session_recovery import CodexSessionTracker, CodexSubagentTracker
from monitor_app.codex_session_store import acknowledge_codex_status, read_codex_data
from monitor_app.antigravity_hook import (
    AntigravityStatus,
    acknowledge_antigravity_status,
    antigravity_status_path,
    read_antigravity_status,
)
from monitor_app.monitor_i18n import text
from monitor_app.monitor_preferences import Preferences, update_preferences
from monitor_app.monitor_usage import Quota
from monitor_app.session_tree import SessionRow

if TYPE_CHECKING:
    from monitor_app.antigravity_usage import AntigravityQuota
    from monitor_app.codex_approval import CodexApprovalWatch
    from monitor_app.qt.tray import MonitorTray


def _acknowledge_demo_row(status: AntigravityStatus | cs.ClaudeStatus, row: SessionRow):
    completed = next((item for item in status.items
                      if (item.session_id, item.updated_at, item.state) ==
                         (row.session_id, row.updated_at, row.state)), None)
    if completed is None:
        return status
    remaining = tuple(
        replace(item, state="idle") if item is completed else item
        for item in status.items if item is not completed or item.pinned or item.is_parent
    )
    return replace(status, unread_done_count=max(0, status.unread_done_count - 1), items=remaining)


def read_gpt_status_snapshot(path: Path, previous: dict[str, Any], previous_stamp: tuple[int, int] | None,
                             sessions: CodexSessionTracker, subagents: CodexSubagentTracker,
                             pinned: tuple[str, ...], acknowledgments: dict[str | None, float]) -> tuple:
    try:
        info = path.stat()
        stamp = (info.st_mtime_ns, info.st_size)
    except FileNotFoundError:
        stamp = (0, 0)
    data = previous if stamp == previous_stamp else read_codex_data(path)
    try:
        updated = sessions.reconcile(path, data)
        if updated is not None:
            data = updated
    except OSError:
        logging.debug("CODEX_STATUS_READ_RETRY")
    subagents.refresh(data, pinned)
    acknowledged = {}
    for session_id, through in acknowledgments.items():
        try:
            data = acknowledge_codex_status(path, session_id=session_id, through=through, subagents=subagents.entries)
        except OSError:
            logging.debug("CODEX_ACK_READ_RETRY")
        else:
            acknowledged[session_id] = through
    completions = gs.new_completion_ids(data, previous, 0) if data is not previous else ()
    completed_subagents = subagents.completed_subagents(completions) if completions else frozenset()
    return data, stamp, subagents.entries, acknowledged, completed_subagents


class MonitorSessionUpdates:
    """Own session snapshots and keep async reads on the monitor refresh loop."""

    def __init__(
        self,
        *,
        demo: bool,
        tray: MonitorTray | None,
        background: ThreadPoolExecutor,
        gpt_path: Path,
        approval_watch: CodexApprovalWatch | None,
        gpt_alerts_since: float,
        get_preferences: Callable[[], Preferences],
        queue_completion_sound: Callable[[str], None],
    ) -> None:
        self._demo = demo
        self._tray = tray
        self._background = background
        self._gpt_path = gpt_path
        self._codex_auto_resume = None if demo else CodexAutoResume(gpt_path, background)
        self._resume_checks_changed = False
        self._approval_watch = approval_watch
        self._gpt_alerts_since = gpt_alerts_since
        self._get_preferences = get_preferences
        self._queue_completion_sound = queue_completion_sound
        self._current_service: Callable[[], str | None] | None = None
        self._approval_inputs: dict[str, tuple] = {}
        self._approval_titles: frozenset[str] = frozenset()
        self._ag_path = antigravity_status_path()
        self._ag_auto_resume = None if demo else AntigravityAutoResume(self._ag_path, background)
        self._ag_reader = BackgroundStatusRead()
        self._ag_revision = 0
        try:
            self.ag_status = AntigravityStatus(working_count=1, latest_title="SampleProject", items=(
                SessionRow("working", "SampleProject", "Demo task", "Gemini 3 Pro", time.time() - 90, session_id="demo-ag"),
            )) if self._demo else read_antigravity_status(
                self._ag_path, pinned=self._get_preferences().ag_pinned_sessions,
            )
        except OSError:
            logging.warning("ANTIGRAVITY_STATUS_READ_RETRY at start")
            self.ag_status = AntigravityStatus()  # 1초 뒤 poll_antigravity가 다시 읽음
        self._last_seen_completed = max(self.ag_status.last_completed_at, gpt_alerts_since)
        self._cl_status_path = cs.claude_status_path()
        self._cl_live_sessions_dir = claude_live_sessions_path()
        self._cl_reader = BackgroundStatusRead()
        self._cl_revision = 0
        self._focus_acknowledgments: dict[str, float] = {}
        if self._demo:
            self.cl_status = cs.ClaudeStatus(working_count=2, unread_done_count=1, latest_title="Sample Project Demo", items=(
                cs.ClaudeRow("working", "Sample Project Demo", "Demo prompt", "Opus", time.time() - 120, session_id="demo-pm", pinned=True, context_percent=42),
                cs.ClaudeRow("working", "Graph fixes", "Fix the chart ticks", "Sonnet", time.time() - 30, level=1, context_percent=12),
                cs.ClaudeRow("done", "Documentation", "", "Sonnet", time.time() - 600, level=1, session_id="demo-docs", context_percent=8),
                cs.ClaudeRow("folder", "ai-cli-monitor"),
                cs.ClaudeRow("waiting", "Monitor", "Permission check", "", time.time() - 45, level=1, session_id="demo-app"),
            ))
        else:
            try:
                self.cl_status = cs.read_claude_status(self._cl_status_path, pinned=self._get_preferences().pinned_sessions,
                                                       resolve_transcripts=False)
            except OSError:
                logging.warning("CLAUDE_STATUS_READ_RETRY at start")
                self.cl_status = cs.ClaudeStatus()  # 1초 뒤 poll_claude가 다시 읽음
        self._cl_last_seen_completed = max(self.cl_status.last_completed_at, gpt_alerts_since)
        self._gpt_stamp: tuple[int, int] | None = None
        self._gpt_pending: Future | None = None
        self._gpt_children: dict[str, Any] = {}
        self._gpt_age_bucket = 0
        self._gpt_sessions = CodexSessionTracker()
        self._gpt_subagents = CodexSubagentTracker()
        self._gpt_data: dict[str, Any] = {"sessions": {}}
        self._gpt_acknowledgments: dict[str | None, float] = {}
        if self._demo:
            demo_time = time.time()
            self._gpt_data["sessions"] = {
                "demo-gpt-parent": dict(name="[PM] Sample Project demo", cwd=r"C:\SampleProject", state="idle",
                                        model="gpt-6.2", updated_at=demo_time - 480, started_at=demo_time - 900),
                "demo-gpt-child": dict(name="Editor", cwd=r"C:\SampleProject", state="working",
                                       prompt="Organize the editor buttons", model="gpt-6.2",
                                       reasoning_effort="high", reasoning_effort_model="gpt-6.2",
                                       updated_at=demo_time - 60, started_at=demo_time - 400),
                "demo-gpt-wait": dict(name="Setup check", cwd=r"C:\ai-cli-monitor", state="waiting",
                                      pending_requests=[["demo-question", "request_user_input"]],
                                      prompt="Check the installation files", model="gpt-6.2", updated_at=demo_time - 120,
                                      started_at=demo_time - 500),
                "demo-gpt-done": dict(name="Document review", cwd=r"C:\ai-cli-monitor", state="done", unread_done=True,
                                      prompt="Read the settings guide", model="gpt-6.2", updated_at=demo_time - 180,
                                      started_at=demo_time - 600),
            }
        self.gpt_status = gs.summarize_codex_status(
            self._gpt_data, pinned=self._get_preferences().gpt_pinned_sessions, approval_titles=self._approval_titles,
        )

    def discovery_targets(self) -> dict[str, Path]:
        if self._demo:
            return {}
        return {"claude": self._cl_status_path, "codex": self._gpt_path, "antigravity": self._ag_path}

    def watch_completion_focus(self, current_service: Callable[[], str | None]) -> None:
        """Use the existing foreground watcher when a completion is observed."""
        self._current_service = current_service

    def _completion_is_focused(self, provider: str) -> bool:
        try:
            return self._current_service is not None and self._current_service() == provider
        except Exception:
            logging.debug("COMPLETION_FOREGROUND_LOOKUP_FAILED", exc_info=True)
            return False

    def _announce_status_completion(self, provider: str, service: str, status: AntigravityStatus | cs.ClaudeStatus,
                                    after: float) -> None:
        silent = self._completion_is_focused(provider)
        if not silent:
            for row in status.items:
                if row.state in ("done", "error") and row.updated_at > after and not row.is_subagent:
                    self._queue_completion_sound(provider)
        if self._tray is not None:
            language = self._get_preferences().language
            fallback = "session.notification_done" if provider == "claude" else "session.notification_count"
            summary = status.latest_title or text(language, fallback, count=status.unread_done_count)
            self._tray.show_notification(text(language, "session.notification", service=service), summary, silent=silent)

    def acknowledge_antigravity(self, row: SessionRow) -> bool:
        if not row.session_id or row.state not in ("done", "error"):
            return False
        try:
            if self._demo:
                self.ag_status = _acknowledge_demo_row(self.ag_status, row)
            else:
                self.ag_status = acknowledge_antigravity_status(
                    self._ag_path, session_id=row.session_id, through=row.updated_at,
                    pinned=self._get_preferences().ag_pinned_sessions,
                    resume_checks=self._ag_auto_resume.checks,
                )
        except OSError:
            logging.warning("ANTIGRAVITY_ACK_READ_RETRY")
            return False
        self._ag_revision += 1
        return True

    def acknowledge_focused_service(self, provider: str, through: float) -> None:
        """Queue a service-wide acknowledgment from a Windows foreground event."""
        if self._demo:
            return
        if provider == "codex":
            self._gpt_acknowledgments[None] = max(through, self._gpt_acknowledgments.get(None, 0.0))
            self.poll_gpt()
            return
        if provider == "claude":
            self._cl_revision += 1
            poll = self.poll_claude
        elif provider == "antigravity":
            self._ag_revision += 1
            poll = self.poll_antigravity
        else:
            return
        self._focus_acknowledgments[provider] = max(through, self._focus_acknowledgments.get(provider, 0.0))
        poll()

    def poll_antigravity(self) -> None:
        if not self._demo:
            checks = self._ag_auto_resume.checks
            stamp = (*file_stamp(self._ag_path), int(time.monotonic() // 30), checks)
            through = self._focus_acknowledgments.get("antigravity")
            reader = read_antigravity_status
            options = {}
            if through is not None:
                reader = acknowledge_antigravity_status
                options = {"session_id": None, "through": through}
            updated = self._ag_reader.poll(
                self._background, stamp, reader, self._ag_path,
                revision=self._ag_revision, pinned=self._get_preferences().ag_pinned_sessions, resume_checks=checks, **options,
            )
            if updated is not None:
                self._focus_acknowledgments.pop("antigravity", None)
                newly_completed = updated.last_completed_at > self._last_seen_completed and any(
                    row.state in ("done", "error") and row.updated_at > self._last_seen_completed and not row.is_subagent
                    for row in updated.items
                )
                if newly_completed:
                    self._announce_status_completion("antigravity", "Antigravity", updated, self._last_seen_completed)
                self.ag_status = updated
                if updated.last_completed_at > self._last_seen_completed:
                    self._last_seen_completed = updated.last_completed_at

    def _save_pin_toggle(self, field: str, session_id: str, *, limit: int | None = None) -> Preferences | None:
        """고정 목록을 저장하고 성공하면 새 설정을 반환합니다."""
        prefs = self._get_preferences()
        pins = list(getattr(prefs, field))
        if session_id in pins:
            pins.remove(session_id)
        elif limit is None or len(pins) < limit:
            pins.append(session_id)
        else:
            return None
        updated = replace(prefs, **{field: tuple(pins)})
        if not self._demo:  # 데모는 실제 설정 파일을 건드리지 않습니다
            try:
                update_preferences({field: tuple(pins)})
            except OSError:
                logging.exception("PIN_SAVE_ERROR")
                return None
        return updated

    def toggle_ag_pin(self, session_id: str) -> Preferences | None:
        updated = self._save_pin_toggle("ag_pinned_sessions", session_id)
        if updated is None:
            return None
        if self._demo:
            pins = updated.ag_pinned_sessions
            self.ag_status = replace(self.ag_status, items=tuple(
                replace(row, pinned=row.session_id in pins) for row in self.ag_status.items))
        self._ag_revision += 1
        return updated

    def toggle_pin(self, session_id: str) -> Preferences | None:
        updated = self._save_pin_toggle("pinned_sessions", session_id)
        if updated is None:
            return None
        if self._demo:
            pins = updated.pinned_sessions
            self.cl_status = replace(self.cl_status, items=tuple(
                replace(row, pinned=row.session_id in pins) for row in self.cl_status.items))
        self._cl_revision += 1
        return updated

    def acknowledge_claude(self, row: SessionRow) -> bool:
        if not row.session_id or row.state != "done":
            return False
        if self._demo:
            self.cl_status = _acknowledge_demo_row(self.cl_status, row)
        else:
            try:
                # The write returns hook data only. Keep the transcript-verified list until
                # the background reader can confirm which other sessions still need input.
                cs.acknowledge_claude_status(
                    self._cl_status_path, session_id=row.session_id, through=row.updated_at,
                    pinned=self._get_preferences().pinned_sessions,
                )
            except OSError:
                logging.warning("CLAUDE_ACK_READ_RETRY")
                return False
        self._cl_revision += 1
        self.poll_claude()
        return True

    def poll_claude(self) -> None:
        if not self._demo:
            stamp = (file_stamp(self._cl_status_path), file_stamp(cs.claude_sessions_path()), int(time.monotonic() // 30))
            through = self._focus_acknowledgments.get("claude")
            reader = cs.read_claude_status
            options = {}
            if through is not None:
                reader = cs.acknowledge_claude_status
                options = {"session_id": None, "through": through, "resolve_transcripts": True}
            updated = self._cl_reader.poll(
                self._background, stamp, reader, self._cl_status_path,
                revision=self._cl_revision, pinned=self._get_preferences().pinned_sessions,
                live_sessions_dir=self._cl_live_sessions_dir, **options,
            )
            if updated is not None:
                self._focus_acknowledgments.pop("claude", None)
                self.cl_status = updated
                if self.cl_status.last_completed_at > self._cl_last_seen_completed:
                    if self.cl_status.unread_done_count:
                        self._announce_status_completion("claude", "Claude", updated, self._cl_last_seen_completed)
                    self._cl_last_seen_completed = self.cl_status.last_completed_at

    def toggle_gpt_pin(self, session_id: str) -> Preferences | None:
        updated = self._save_pin_toggle("gpt_pinned_sessions", session_id, limit=20)
        if updated is None:
            return None
        self.gpt_status = gs.summarize_codex_status(
            self._gpt_data, pinned=updated.gpt_pinned_sessions,
            approval_titles=self._approval_titles, subagents=self._gpt_children,
        )
        return updated

    def acknowledge_gpt(self, row: SessionRow) -> bool:
        if not row.session_id or row.state != "done":
            return False
        if self._demo:
            entry = self._gpt_data["sessions"].get(row.session_id)
            if not entry or entry["state"] != "done" or entry["updated_at"] != row.updated_at:
                return False
            entry["unread_done"] = False
            self.gpt_status = gs.summarize_codex_status(
                self._gpt_data, pinned=self._get_preferences().gpt_pinned_sessions,
                approval_titles=self._approval_titles, subagents=self._gpt_children,
            )
        else:
            self._gpt_acknowledgments[row.session_id] = max(
                row.updated_at, self._gpt_acknowledgments.get(row.session_id, 0.0)
            )
            self.poll_gpt()
        return True

    def observe_codex_quota(self, readings: list[Quota], measured_at: float) -> None:
        if self._codex_auto_resume is not None:
            self._resume_checks_changed |= self._codex_auto_resume.poll(
                readings, measured_at, self._get_preferences().codex_auto_resume_since, (self._gpt_stamp,),
            )

    def observe_antigravity_quota(self, readings: list[AntigravityQuota], measured_at: float) -> None:
        since = self._get_preferences().antigravity_auto_resume_since
        if self._ag_auto_resume is None or (not since and not self._ag_auto_resume.checks):
            return
        gemini = [
            Quota("", item.remaining_percent, int(item.reset_at) if item.reset_at is not None else None,
                  item.duration_minutes)
            for item in readings if item.group == "gemini"
        ]
        self._ag_auto_resume.poll(gemini, measured_at, since, file_stamp(self._ag_path))

    def close(self) -> None:
        if self._codex_auto_resume is not None:
            self._codex_auto_resume.close()
        if self._ag_auto_resume is not None:
            self._ag_auto_resume.close()

    def poll_gpt(self) -> None:
        age_bucket = int(time.monotonic() // 30)
        redraw = self._resume_checks_changed or age_bucket != self._gpt_age_bucket
        self._resume_checks_changed = False
        self._gpt_age_bucket = age_bucket
        if self._approval_watch is not None and self._approval_watch.titles != self._approval_titles:
            self._approval_titles = self._approval_watch.titles
            redraw = True
        if self._gpt_pending is not None and self._gpt_pending.done():
            future = self._gpt_pending
            self._gpt_pending = None
            try:
                data, self._gpt_stamp, children, acknowledged, completed_subagents = future.result()
            except OSError:
                logging.debug("CODEX_STATUS_READ_RETRY")
            else:
                if data is not self._gpt_data:
                    completions = [sid for sid in gs.new_completion_ids(data, self._gpt_data, self._gpt_alerts_since)
                                   if sid not in completed_subagents]
                    if completions and not self._completion_is_focused("codex"):
                        for _sid in completions:
                            self._queue_completion_sound("codex")
                snapshot_changed = data is not self._gpt_data or children != self._gpt_children
                redraw |= snapshot_changed
                if snapshot_changed and self._approval_watch is not None:
                    inputs = gs.approval_watch_inputs(data, children)
                    if inputs != self._approval_inputs:
                        self._approval_watch.refresh_windows(status_changed=True)
                        self._approval_inputs = inputs
                self._gpt_data, self._gpt_children = data, children
                for session_id, through in acknowledged.items():
                    if self._gpt_acknowledgments.get(session_id) == through:
                        del self._gpt_acknowledgments[session_id]
        if redraw:
            self.gpt_status = gs.summarize_codex_status(
                self._gpt_data, pinned=self._get_preferences().gpt_pinned_sessions,
                approval_titles=self._approval_titles, subagents=self._gpt_children,
                resume_checks=self._codex_auto_resume.checks if self._codex_auto_resume else frozenset(),
            )
        if not self._demo and self._gpt_pending is None:
            self._gpt_pending = self._background.submit(
                read_gpt_status_snapshot, self._gpt_path, self._gpt_data, self._gpt_stamp,
                self._gpt_sessions, self._gpt_subagents, self._get_preferences().gpt_pinned_sessions,
                self._gpt_acknowledgments.copy(),
            )
