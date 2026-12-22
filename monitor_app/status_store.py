"""Persist local status records in JSON files."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import time


class StatusReadError(OSError):
    """상태 파일이 있는데 읽지 못함(다른 프로세스가 쓰는 중 등). '세션 없음'과 구분합니다."""


def load_status_strict(target: Path, attempts: int = 8, *, require_sessions: bool = False) -> dict:
    """파일이 없으면 빈 상태, 잠깐 읽기 실패면 몇 번 다시 시도하고 그래도 안 되면 StatusReadError.

    예전처럼 읽기 실패를 빈 상태로 보면 화면에서 세션이 잠깐 사라지고,
    훅은 빈 상태 위에 덮어써서 다른 세션 기록을 지울 수 있습니다."""
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"sessions": {}, "last_completed_at": 0.0}
        except (OSError, ValueError) as exc:
            last_error = exc
            time.sleep(0.025 * (attempt + 1))
            continue
        if require_sessions and (not isinstance(data, dict) or not isinstance(data.get("sessions"), dict)):
            raise StatusReadError(f"{target.name} 세션 형식이 올바르지 않습니다.")
        if not isinstance(data, dict):
            return {"sessions": {}, "last_completed_at": 0.0}
        if not isinstance(data.get("sessions"), dict):
            data["sessions"] = {}
        try:
            data["last_completed_at"] = float(data.get("last_completed_at", 0.0))
        except (TypeError, ValueError):
            data["last_completed_at"] = 0.0
        return data
    raise StatusReadError(f"{target.name} 읽기 실패: {last_error}")


@contextmanager
def status_file_lock(target: Path, timeout: float = 0.5):
    """Serialize the entire read-modify-write operation or raise on contention."""
    lock_path = target.with_name(f"{target.name}.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
        else:
            import fcntl

        deadline = time.monotonic() + timeout
        while True:
            try:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OSError(f"{target.name} 상태 잠금 시간 초과") from exc
                time.sleep(min(0.015, remaining))
        yield  # Closing the handle releases the OS lock.


def save_status_data(data: dict, path: Path) -> None:
    """Atomically write status dictionary to disk."""
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f"{path.stem}.", suffix=".tmp",
                                mode="w", encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(payload)
        for attempt in range(4):
            try:
                temporary.replace(path)
                return
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.03)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
