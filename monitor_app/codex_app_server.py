"""Provide the monitor's stdio connection to the Codex App Server."""
from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from monitor_app.cli_discovery import PROBE_ENV, cli_environment
from monitor_app.monitor_i18n import Message


class UsageError(RuntimeError):
    pass


def find_codex_executable(
    *,
    windows: bool | None = None,
    environ: dict[str, str] | None = None,
    home: Path | None = None,
) -> str:
    """Find Codex via the explicit override, PATH, or known desktop install locations."""
    env = os.environ if environ is None else environ
    is_windows = os.name == "nt" if windows is None else windows
    is_macos = not is_windows and sys.platform == "darwin"

    override_name = "AI_CLI_MONITOR_CODEX_BIN"
    override = env.get(override_name)
    if override:
        candidate = Path(os.path.expandvars(override)).expanduser()
        if candidate.is_file() and (not is_macos or os.access(candidate, os.X_OK)):
            return str(candidate)
        raise UsageError(Message("error.codex_override_missing", setting=override_name, path=candidate))

    if is_macos:
        user_home = Path.home() if home is None else home
        result = shutil.which("codex", path=cli_environment(env, home=user_home)["PATH"])
        if result:
            return result
        bundle_paths = (
            "ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
            "Codex.app/Contents/Resources/codex",
        )
        for applications in (user_home / "Applications", Path("/Applications")):
            for relative_path in bundle_paths:
                candidate = applications / relative_path
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)
        raise UsageError(Message("error.codex_cli_missing_macos"))

    for command in ("codex.exe", "codex.cmd", "codex"):
        result = shutil.which(command)
        if result:
            return result

    if is_windows:
        user_home = Path.home() if home is None else home
        appdata = Path(env.get("LOCALAPPDATA") or (user_home / "AppData" / "Local"))
        app_bin = appdata / "OpenAI" / "Codex" / "bin"
        extension_dir = user_home / ".vscode" / "extensions"
        # 앱 내장 CLI를 우선 사용. 앱 업데이트로 변경되는 버전/해시 이름은 고정하지 않음.
        groups = [
            app_bin.glob("*/codex.exe"),
            extension_dir.glob("openai.chatgpt-*/bin/windows-x86_64/codex.exe"),
        ]
        for group in groups:
            candidates = [path for path in group if path.is_file()]
            if candidates:
                return str(max(candidates, key=lambda path: path.stat().st_mtime))

    raise UsageError(Message("error.codex_cli_missing"))


def codex_command() -> list[str]:
    """Codex App Server 자식 프로세스를 시작하는 명령."""
    executable = find_codex_executable()
    if os.name == "nt" and Path(executable).suffix.lower() in {".cmd", ".bat"}:
        shell = os.environ.get("ComSpec", r"C:\Windows\System32\cmd.exe")
        return [shell, "/d", "/s", "/c", f'""{executable}" app-server"']
    return [executable, "app-server"]


class CodexConnectionError(UsageError):
    """The App Server transport cannot send or receive requests."""


class CodexRequestTimeout(UsageError):
    """The App Server did not answer this request in time."""


class CodexRpcError(UsageError):
    def __init__(self, code: Any, message: str) -> None:
        super().__init__(Message("error.codex_rpc", detail=message) if message else Message("error.codex_unknown"))
        self.code = code
        self.message = message


class CodexAppServer:
    """사용량과 세션 메타데이터를 읽는 stdio JSON-RPC 클라이언트."""

    def __init__(self, timeout: float = 12.0) -> None:
        self.timeout = timeout
        self.process: subprocess.Popen[str] | None = None
        self.responses: queue.Queue[dict[str, Any]] = queue.Queue()
        self._request_id = 0

    @property
    def connected(self) -> bool:
        proc = self.process
        return proc is not None and proc.poll() is None

    def open(self) -> None:
        if self.process is not None:
            return
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self.process = subprocess.Popen(
            codex_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=flags, env={**cli_environment(), PROBE_ENV: "1"},
        )
        threading.Thread(target=self._read_stdout, daemon=True, name="CodexReader").start()
        try:
            self.request("initialize", {
                "clientInfo": {"name": "ai_cli_monitor", "title": "AI CLI 모니터", "version": "0.4.2"},
                "capabilities": {"experimentalApi": True},
            })
            self._send({"method": "initialized", "params": {}})
        except Exception:
            self.close()
            raise

    def _read_stdout(self) -> None:
        proc = self.process
        if not proc or not proc.stdout:
            return
        for line in proc.stdout:
            try:
                item = json.loads(line)
                if isinstance(item, dict) and isinstance(item.get("id"), int):
                    self.responses.put(item)
            except ValueError:
                continue

    def _send(self, message: dict[str, Any]) -> None:
        proc = self.process
        if proc is None or proc.poll() is not None or proc.stdin is None:
            raise CodexConnectionError(Message("error.codex_server_closed"))
        line = json.dumps(message, ensure_ascii=False) + "\n"
        try:
            proc.stdin.write(line)
            proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise CodexConnectionError(Message("error.codex_server_send")) from exc

    def request(self, method: str, params: Any = None, *, timeout: float | None = None) -> Any:
        self._request_id += 1
        request_id = self._request_id
        request: dict[str, Any] = {"method": method, "id": request_id}
        if params is not None:
            request["params"] = params
        self._send(request)
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while time.monotonic() < deadline:
            try:
                item = self.responses.get(timeout=min(0.4, max(0.01, deadline - time.monotonic())))
            except queue.Empty:
                if not self.connected:
                    raise CodexConnectionError(Message("error.codex_server_early_exit"))
                continue
            if item.get("id") != request_id:
                continue
            if "error" in item:
                raw = item["error"]
                msg = str(raw.get("message") or "") if isinstance(raw, dict) else str(raw or "")
                raise CodexRpcError(raw.get("code") if isinstance(raw, dict) else None, msg)
            return item.get("result")
        raise CodexRequestTimeout(Message("error.codex_timeout"))

    def read_limits(self) -> dict[str, Any]:
        result = self.request("account/rateLimits/read")
        if not isinstance(result, dict):
            raise UsageError(Message("error.codex_bad_usage"))
        return result

    def read_thread(self, session_id: str) -> dict[str, Any] | None:
        try:
            result = self.request("thread/read", {"threadId": session_id, "includeTurns": False}, timeout=0.6)
        except CodexRpcError as exc:
            msg = exc.message.casefold()
            missing = (f"thread not found: {session_id}", f"thread not loaded: {session_id}",
                       f"no rollout found for thread id {session_id}", f"thread {session_id} not found")
            if exc.code in (-32600, -32602) and any(msg.endswith(item.casefold()) for item in missing):
                return None
            raise
        thread = result.get("thread") if isinstance(result, dict) else None
        if not isinstance(thread, dict) or thread.get("id") != session_id:
            raise UsageError(Message("error.codex_bad_thread"))
        return thread

    def close(self) -> None:
        proc, self.process = self.process, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)

    def __enter__(self) -> "CodexAppServer":
        self.open()
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
