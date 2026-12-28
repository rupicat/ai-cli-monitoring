"""Maintain Claude Code quota snapshots."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
import sys
import time
from typing import TYPE_CHECKING, Any

from monitor_app.app_storage import data_directory, file_stamp
from monitor_app.background_status_read import BackgroundStatusRead
from monitor_app.cli_discovery import PROBE_ENV, cli_environment
from monitor_app.monitor_i18n import text
from monitor_app.status_store import load_status_strict, save_status_data, status_file_lock

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor


def claude_usage_path() -> Path:
    return data_directory() / "claude-usage.json"


@dataclass(frozen=True)
class ClaudeWindow:
    used: float
    resets_at: float


@dataclass(frozen=True)
class ClaudeUsage:
    five_hour: ClaudeWindow | None = None
    seven_day: ClaudeWindow | None = None
    saved_at: float = 0.0


def _window(raw: Any) -> ClaudeWindow | None:
    if not isinstance(raw, dict):
        return None
    try:
        used = float(raw["used_percentage"])
    except (KeyError, TypeError, ValueError):
        return None
    try:
        resets_at = float(raw.get("resets_at") or 0)
    except (TypeError, ValueError):
        resets_at = 0.0
    return ClaudeWindow(max(0.0, min(100.0, used)), resets_at)


def record_statusline(payload: dict[str, Any], *, path: Path | None = None, now: float | None = None) -> bool:
    """Save rate limits from a statusline payload. Returns True when written."""
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return False
    five, seven = _window(limits.get("five_hour")), _window(limits.get("seven_day"))
    if five is None and seven is None:
        return False
    target = path or claude_usage_path()
    # 상태 표시줄은 60초마다 다시 실행되지만, 값은 그 세션이 마지막으로 API 응답을 받은 때의 것입니다.
    # 그래서 "값을 받은 시각" = 그 세션 대화 기록 파일의 마지막 수정 시각으로 봅니다.
    data_time = time.time() if now is None else now
    transcript = payload.get("transcript_path")
    if now is None and isinstance(transcript, str) and transcript:
        try:
            data_time = min(data_time, os.path.getmtime(transcript))
        except OSError:
            logging.debug("CLAUDE_USAGE_TRANSCRIPT_STAMP_UNAVAILABLE", exc_info=True)
    # Claude Code는 초기화 시각이 지난 창을 빼고 보냅니다. 그 창은 이전 값을 남겨 두어
    # 화면에서 "초기화됨(100% 남음)"으로 보이게 합니다.
    return _store_usage(target, data_time, "statusline",
                        limits.get("five_hour") if five else None,
                        limits.get("seven_day") if seven else None)


def _store_usage(target: Path, sampled_at: float, source: str, five_hour: Any, seven_day: Any) -> bool:
    with status_file_lock(target, timeout=2.0):
        previous = load_status_strict(target)
        try:
            previous_time = float(previous.get("saved_at") or 0)
        except (TypeError, ValueError):
            previous_time = 0.0
        if sampled_at < previous_time:
            return False
        save_status_data({
            "saved_at": sampled_at,
            "source": source,
            "five_hour": five_hour or previous.get("five_hour"),
            "seven_day": seven_day or previous.get("seven_day"),
        }, target)
    return True


def read_claude_usage(path: Path | None = None) -> ClaudeUsage:
    data = load_status_strict(path or claude_usage_path())  # 잠깐 읽기 실패면 StatusReadError
    try:
        saved_at = float(data.get("saved_at") or 0)
    except (TypeError, ValueError):
        saved_at = 0.0
    return ClaudeUsage(_window(data.get("five_hour")), _window(data.get("seven_day")), saved_at)


def remaining_percent(window: ClaudeWindow, now: float) -> int:
    """Remaining percent; a window whose reset time has passed is full again."""
    if window.resets_at and now >= window.resets_at:
        return 100
    return max(0, min(100, round(100 - window.used)))


def format_usage_line(usage: ClaudeUsage, now: float | None = None) -> str:
    timestamp = time.time() if now is None else now
    parts = []
    for label, window in (("5시간", usage.five_hour), ("1주", usage.seven_day)):
        if window is not None:
            parts.append(f"{label} {remaining_percent(window, timestamp)}%")
    return " · ".join(parts) + " 남음" if parts else ""


def lowest_remaining(usage: ClaudeUsage, now: float | None = None) -> int | None:
    timestamp = time.time() if now is None else now
    values = [remaining_percent(w, timestamp) for w in (usage.five_hour, usage.seven_day) if w is not None]
    return min(values) if values else None


def format_age(saved_at: float, now: float | None = None, *, language: str = "ko", show_seconds: bool = False) -> str:
    if not saved_at:
        return ""
    seconds = max(0, (time.time() if now is None else now) - saved_at)
    if seconds < 60:
        return text(language, "usage.age_seconds", count=int(seconds)) if show_seconds else text(language, "usage.age_now")
    if seconds < 3600:
        return text(language, "usage.age_minutes", count=int(seconds // 60))
    if seconds < 86400:
        return text(language, "usage.age_hours", count=int(seconds // 3600))
    return text(language, "usage.age_days", count=int(seconds // 86400))


class ClaudeUsageCache:
    """Refresh only the usage snapshot on the existing display tick."""

    def __init__(self, *, demo: bool) -> None:
        self._demo = demo
        self._path = claude_usage_path()
        self._reader = BackgroundStatusRead()
        if demo:
            now = time.time()
            self.data = ClaudeUsage(ClaudeWindow(11, now + 3 * 3600), ClaudeWindow(46, now + 2 * 86400), now - 3600)
        else:
            try:
                self.data = read_claude_usage(self._path)
            except OSError:
                logging.warning("CLAUDE_USAGE_READ_RETRY at start")
                self.data = ClaudeUsage()

    def poll(self, executor: ThreadPoolExecutor) -> None:
        if self._demo:
            return
        stamp = (*file_stamp(self._path), int(time.monotonic() // 30))
        usage = self._reader.poll(executor, stamp, read_claude_usage, self._path)
        if usage is not None:
            self.data = usage


def format_statusline(payload: dict[str, Any]) -> str:
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return ""
    return format_usage_line(ClaudeUsage(_window(limits.get("five_hour")), _window(limits.get("seven_day"))))


# ---------------------------------------------------------------- /usage 조회 (GPT 쪽의 CLI 조회와 같은 방식)

USAGE_COMMAND_TIMEOUT = 60

_USAGE_LINE = re.compile(r"^\s*Current (session|week \(all models\))\s*:\s*([0-9]+(?:\.[0-9]+)?)\s*%\s*used(.*)$", re.IGNORECASE)
_RESETS = re.compile(r"resets\s+(.+?)\s*(?:\(([^)]+)\))?\s*$", re.IGNORECASE)


def _parse_reset_time(text: str, tz_name: str | None, now: float) -> float:
    """Parse Claude's localized reset clock, with an optional date and year."""
    from datetime import datetime, timedelta
    tz = None
    if tz_name:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            tz = ZoneInfo(tz_name.strip())
        except (ZoneInfoNotFoundError, ValueError):
            return 0.0
    base = datetime.fromtimestamp(now, tz) if tz else datetime.fromtimestamp(now)
    fields = [word.upper() for word in text.replace(".", "").replace(",", " ").split()
              if word.lower() != "at"]
    inferred_year = len(fields) == 3
    if inferred_year:
        fields.insert(2, str(base.year))
    has_date = len(fields) == 4
    if not has_date and len(fields) != 1:
        return 0.0
    date_format = "%b %d %Y " if has_date else ""
    for clock_format in ("%I:%M%p", "%I%p"):
        try:
            parsed = datetime.strptime(" ".join(fields), date_format + clock_format)
        except ValueError:
            continue
        if has_date:
            candidate = parsed.replace(tzinfo=base.tzinfo)
            if inferred_year and candidate < base - timedelta(days=180):
                candidate = candidate.replace(year=base.year + 1)
        else:
            candidate = base.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
            if candidate < base - timedelta(minutes=1):
                candidate += timedelta(days=1)
        return candidate.timestamp()
    return 0.0


def parse_usage_output(text: str, now: float | None = None) -> dict[str, Any]:
    """`claude -p /usage` 출력에서 5시간(Current session)·1주(Current week (all models)) 값을 읽습니다."""
    timestamp = time.time() if now is None else now
    result: dict[str, Any] = {}
    for line in text.splitlines():
        match = _USAGE_LINE.match(line)
        if not match:
            continue
        key = "five_hour" if match.group(1).lower() == "session" else "seven_day"
        rest = match.group(3)
        resets_at = 0.0
        reset_match = _RESETS.search(rest)
        if reset_match:
            resets_at = _parse_reset_time(reset_match.group(1), reset_match.group(2), timestamp)
        result[key] = {"used_percentage": float(match.group(2)), "resets_at": resets_at}
    return result


def _find_claude(env: dict[str, str]) -> str | None:
    import shutil

    if sys.platform == "darwin":
        return shutil.which("claude", path=env["PATH"])
    found = shutil.which("claude")
    if found:
        return found
    for candidate in (Path.home() / ".local" / "bin" / "claude.exe",
                      Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "claude.exe"):
        if candidate.is_file():
            return str(candidate)
    return None


def refresh_usage_from_cli(path: Path | None = None, *, on_start: Any = None) -> bool:
    """`claude -p /usage --no-session-persistence`로 계정 전체 사용량을 읽어 저장. 모델 호출 없음."""
    import subprocess
    env = cli_environment()
    env[PROBE_ENV] = "1"
    exe = _find_claude(env)
    if not exe:
        raise RuntimeError("claude 실행 파일을 찾지 못했습니다")
    # --strict-mcp-config: MCP 서버를 띄우지 않음 / --setting-sources project: 사용자 설정의 훅·상태 표시줄을
    # 읽지 않음 / 앱 데이터 폴더에서 실행: 프로젝트 설정·git 조회 없음. 로그인(구독) 정보는 그대로 씀.
    workdir = data_directory()
    workdir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [exe, "-p", "/usage", "--no-session-persistence", "--strict-mcp-config", "--setting-sources", "project"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=str(workdir),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if on_start is not None:
        on_start(proc)  # 앱 종료 시 실행 중인 조회를 끝낼 수 있게 넘겨 줌
    try:
        stdout, _stderr = proc.communicate(timeout=USAGE_COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    text = stdout.decode("utf-8", "replace")
    parsed = parse_usage_output(text)
    if not parsed:
        raise RuntimeError(f"/usage 출력에서 사용량을 찾지 못했습니다 (exit {proc.returncode})")
    return _store_usage(path or claude_usage_path(), time.time(), "usage-command",
                        parsed.get("five_hour"), parsed.get("seven_day"))


class ClaudeUsagePoller:
    """Run Claude usage requests from the shared refresh clock on a separate worker."""

    def __init__(self) -> None:
        import threading
        self.wake = threading.Event()
        self.stop_event = threading.Event()
        self.last_error = ""
        self.thread = threading.Thread(target=self._run, name="ClaudeUsagePoller", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def refresh(self) -> None:
        self.wake.set()

    def close(self) -> None:
        self.stop_event.set()
        self.wake.set()
        self._kill_running()

    def _kill_running(self) -> None:
        proc = getattr(self, "process", None)
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                logging.debug("CLAUDE_USAGE_PROCESS_ALREADY_EXITED", exc_info=True)

    def _started(self, proc: Any) -> None:
        self.process = proc
        if self.stop_event.is_set():  # close()가 조회 시작 직전에 불린 경우
            self._kill_running()

    def _run(self) -> None:
        while not self.stop_event.is_set():
            self.wake.wait()
            self.wake.clear()
            if self.stop_event.is_set():
                break
            try:
                refresh_usage_from_cli(on_start=self._started)
                self.last_error = ""
            except Exception as exc:  # A failed read leaves the previous sample intact.
                self.last_error = str(exc)
                logging.warning("CLAUDE_USAGE_REFRESH_ERROR %s", exc)
