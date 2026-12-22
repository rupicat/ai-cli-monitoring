"""Refresh Codex monitor data over a single App Server connection."""
from __future__ import annotations

import logging
import queue
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from monitor_app.codex_app_server import CodexAppServer, CodexConnectionError, CodexRequestTimeout, UsageError
from monitor_app.codex_thread_metadata import CodexThreadMetadata
from monitor_app.monitor_i18n import Message
from monitor_app.monitor_usage import Quota, parse_quota_snapshot


RETRY_SECONDS = 8  # 조회 실패 후 사용량은 한 번만 재시도


class UsagePoller:
    """Own the background worker for Codex usage and session metadata reads."""

    def __init__(self, inbox: queue.Queue[tuple[str, Any]], demo: bool = False,
                 *, session_path: Path | None = None) -> None:
        self.session_path = None if demo else session_path
        self.thread_metadata = CodexThreadMetadata()
        self.inbox = inbox
        self.demo = demo
        self.stop_event = threading.Event()
        self._wake = threading.Condition()
        self._pending_manual: bool | None = None
        self.client: CodexAppServer | None = None
        self.thread = threading.Thread(target=self._loop, daemon=True, name="UsagePoller")

    def start(self) -> None:
        self.thread.start()

    def refresh(self, *, manual: bool = True) -> None:
        with self._wake:
            # Only one read may be pending, and a periodic wake cannot replace a manual refresh.
            self._pending_manual = manual or self._pending_manual is True
            self._wake.notify_all()

    def close(self) -> None:
        self.stop_event.set()
        with self._wake:
            self._wake.notify_all()
        client = self.client
        if client is not None:
            client.close()
        if self.thread.is_alive():
            self.thread.join(timeout=1)

    def _wait(self, retry_at: float | None) -> str:
        with self._wake:
            while not self.stop_event.is_set():
                if self._pending_manual is not None:
                    manual = self._pending_manual
                    self._pending_manual = None
                    return "manual" if manual else "automatic"
                remaining = None if retry_at is None else retry_at - time.monotonic()
                if remaining is not None and remaining <= 0:
                    return "retry"
                self._wake.wait(remaining)
        return "stop"

    @staticmethod
    def _demo_data() -> dict[str, Any]:
        return {"rateLimits": {
            "planType": "pro",
            "primary": {"usedPercent": 34, "windowDurationMins": 300,
                        "resetsAt": int(time.time()) + 2 * 3600 + 30 * 60},
            "secondary": {"usedPercent": 58, "windowDurationMins": 10080,
                          "resetsAt": int(time.time()) + 3 * 86400 + 4 * 3600},
        }}

    def _get_client(self) -> CodexAppServer:
        client = self.client
        if client is not None and client.connected:
            return client
        self._disconnect()
        client = CodexAppServer()
        client.open()
        self.client = client
        return client

    def _read(self) -> tuple[str, list[Quota], Message | None]:
        limits = self._demo_data() if self.demo else self._get_client().read_limits()
        return parse_quota_snapshot(limits)

    def _refresh_thread_metadata(self, *, reconnect: bool = False) -> None:
        if self.session_path is None or self.stop_event.is_set():
            return
        try:
            if not self.session_path.is_file():
                return
            client = self._get_client() if reconnect else self.client
            if client is not None and not self.stop_event.is_set():
                self.thread_metadata.refresh(client.read_thread, self.session_path)
        except CodexConnectionError:
            self._disconnect()
            logging.debug("CODEX_THREAD_METADATA_DISCONNECTED", exc_info=True)
        except (UsageError, OSError, ValueError):
            logging.debug("CODEX_THREAD_METADATA_RETRY", exc_info=True)

    def _disconnect(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            with suppress(OSError):
                client.close()

    def _loop(self) -> None:
        retry_at = None
        paused = False
        try:
            while not self.stop_event.is_set():
                command = self._wait(retry_at)
                if command == "stop":
                    break
                if command == "manual":
                    retry_at, paused = None, False
                    self.inbox.put(("loading", None))
                elif command == "automatic":
                    if paused:
                        self._refresh_thread_metadata(reconnect=True)
                        continue
                    if retry_at is not None:
                        continue

                try:
                    snapshot = self._read()
                except (UsageError, OSError, ValueError) as exc:
                    logging.exception("USAGE_READ_ERROR retry=%s", command == "retry")
                    if isinstance(exc, (CodexConnectionError, CodexRequestTimeout, OSError)):
                        self._disconnect()
                    if self.stop_event.is_set():
                        break
                    if command == "retry":
                        retry_at, paused = None, True
                        detail = exc.args[0] if len(exc.args) == 1 and isinstance(exc.args[0], Message) else str(exc)
                        self.inbox.put(("error", detail))
                    else:
                        retry_at = time.monotonic() + RETRY_SECONDS
                        self._refresh_thread_metadata()
                    continue

                if self.stop_event.is_set():
                    break
                retry_at = None
                self.inbox.put(("ok", snapshot))
                self._refresh_thread_metadata()
        finally:
            self._disconnect()
