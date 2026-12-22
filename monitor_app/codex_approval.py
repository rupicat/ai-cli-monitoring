"""Run the Windows Codex approval watcher."""
from __future__ import annotations

import base64
import hashlib
import logging
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Event, Lock, Thread


from monitor_app.app_storage import resource_directory
from monitor_app.process_job import limit_child_memory


WATCH_EXE = "codex_approval_watch.exe"
_WATCH_MEMORY_LIMIT = 512 * 1024 * 1024
_WATCH_RECYCLE_EXIT = 75


def compile_approval_watch(source: Path, output: Path) -> None:
    framework = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319"
    subprocess.run([
        str(framework / "csc.exe"), "/nologo", "/codepage:65001", "/target:exe", "/optimize+",
        f"/out:{output}", f"/r:{framework / 'WPF' / 'UIAutomationClient.dll'}",
        f"/r:{framework / 'WPF' / 'UIAutomationTypes.dll'}", str(source),
    ], check=True, capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)


class CodexApprovalWatch:
    """Read Codex sidebar accessibility notifications without clicking or polling."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self.titles: frozenset[str] = frozenset()
        self._stopping = Event()
        self._lock = Lock()
        self._process: subprocess.Popen[str] | None = None
        self._thread = Thread(target=self._watch, name="CodexApprovalWatch", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def refresh_windows(self, *, status_changed: bool = False) -> None:
        with self._lock:
            if self._process is not None and self._process.stdin is not None:
                try:
                    self._process.stdin.write("status\n" if status_changed else "\n")
                    self._process.stdin.flush()
                except (OSError, ValueError):
                    pass

    def close(self) -> None:
        self._stopping.set()
        with self._lock:
            process = self._process
            if process is not None and process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
        if process is not None:
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=2)

    def _executable(self) -> Path:
        folder = resource_directory()
        bundled = folder / WATCH_EXE
        if bundled.is_file():
            return bundled
        source = folder / "codex_approval_watch.cs"
        revision = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
        destination = self.cache_dir / f"codex-approval-{revision}.exe"
        if not destination.is_file():
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.cache_dir) as tmp:
                output = Path(tmp) / WATCH_EXE
                compile_approval_watch(source, output)
                if not destination.is_file():
                    os.replace(output, destination)
        return destination

    def _watch(self) -> None:
        try:
            executable = self._executable()
            while not self._stopping.is_set():
                code = self._read_until_exit(executable)
                if code != _WATCH_RECYCLE_EXIT:
                    if code and not self._stopping.is_set():
                        logging.warning("CODEX_APPROVAL_WATCH_EXITED code=%s", code)
                    return
                logging.info("CODEX_APPROVAL_WATCH_RECYCLE memory_limit_mib=384")
                self._stopping.wait(5)
        except (OSError, ValueError, subprocess.SubprocessError):
            logging.warning("CODEX_APPROVAL_WATCH_UNAVAILABLE", exc_info=True)

    def _read_until_exit(self, executable: Path) -> int:
        with self._lock:
            if self._stopping.is_set():
                return 0
            self._process = process = subprocess.Popen(
                [str(executable)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="ascii",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        try:
            with process:
                try:
                    limit_child_memory(process.pid, _WATCH_MEMORY_LIMIT)
                except OSError:
                    logging.warning("CODEX_APPROVAL_WATCH_MEMORY_LIMIT_FAILED", exc_info=True)
                assert process.stdout is not None
                for line in process.stdout:
                    self.titles = frozenset(base64.b64decode(value, validate=True).decode("utf-8")
                                            for value in line.strip().split(",") if value)
            return process.returncode
        finally:
            with self._lock:
                self._process = None
            self.titles = frozenset()
