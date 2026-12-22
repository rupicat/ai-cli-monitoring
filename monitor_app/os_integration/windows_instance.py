"""Keep one monitor running on Windows and pass a later launch's show request to the first one."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import logging
import threading
import time
from typing import Callable

ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
INFINITE = 0xFFFFFFFF
STOPPED, SHOW_REQUESTED = 0, 1  # WaitForMultipleObjects results for the two handles below.


def instance_name(identity: str) -> str:
    """Name of one script and mode, shared by the mutex and the show event."""
    return "AiCliMonitorTray-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]


class InstanceLock:
    """on_show_request runs on a worker thread, so it must only hand the request to the UI thread."""

    def __init__(self, identity: str, on_show_request: Callable[[], None]) -> None:
        self._name = instance_name(identity)
        self._mutex_name, self._show_name = "Local\\" + self._name, "Local\\" + self._name + "-Show"
        self._on_show_request = on_show_request
        self._mutex = self._show = self._stop = None
        self._thread: threading.Thread | None = None
        self._kernel = kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = [
            (kernel.CreateMutexW, [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
            (kernel.CreateEventW, [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
            (kernel.OpenEventW, [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
            (kernel.SetEvent, [wintypes.HANDLE], wintypes.BOOL),
            (kernel.WaitForMultipleObjects,
             [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD], wintypes.DWORD),
            (kernel.CloseHandle, [wintypes.HANDLE], wintypes.BOOL),
        ]
        for function, arguments, result in signatures:
            function.argtypes, function.restype = arguments, result

    @property
    def held(self) -> bool:
        return self._mutex is not None

    def acquire(self) -> bool:
        """True for the first launch. A later launch asks the first one to show its window and gets False."""
        kernel = self._kernel
        ctypes.set_last_error(0)
        mutex = kernel.CreateMutexW(None, False, self._mutex_name)
        if not mutex:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel.CloseHandle(mutex)
            self._request_show()
            return False
        self._mutex = mutex
        try:
            # Auto-reset: a request made before the listener waits still wakes it once.
            self._show = self._create_event(manual_reset=False, name=self._show_name)
            self._stop = self._create_event(manual_reset=True, name=None)
        except OSError:
            self.close()
            raise
        self._thread = threading.Thread(target=self._wait_for_requests, name="InstanceShowRequests", daemon=True)
        self._thread.start()
        return True

    def close(self) -> None:
        thread = self._thread
        waited_handles = ("_stop", "_show")
        if thread is not None:
            if not self._kernel.SetEvent(self._stop):
                logging.warning("INSTANCE_LISTENER_STOP_FAILED error=%s", ctypes.get_last_error())
            thread.join(timeout=5)
            if thread.is_alive():
                # Closing a handle under a waiting thread is undefined. The thread stays recorded so a later
                # close() cannot do it either; the process exit releases these two handles.
                logging.warning("INSTANCE_LISTENER_STUCK")
                waited_handles = ()
            else:
                self._thread = None
        for name in (*waited_handles, "_mutex"):
            handle = getattr(self, name)
            if handle:
                self._kernel.CloseHandle(handle)
                setattr(self, name, None)

    def _create_event(self, *, manual_reset: bool, name: str | None):
        event = self._kernel.CreateEventW(None, manual_reset, False, name)
        if not event:
            raise ctypes.WinError(ctypes.get_last_error())
        return event

    def _request_show(self) -> None:
        # The first launch may be between taking the mutex and creating its event.
        for _ in range(40):
            event = self._kernel.OpenEventW(EVENT_MODIFY_STATE, False, self._show_name)
            if event:
                delivered = self._kernel.SetEvent(event)
                error = ctypes.get_last_error()
                self._kernel.CloseHandle(event)
                break
            time.sleep(.05)
        else:
            delivered, error = False, "no listener"
        if not delivered:
            logging.warning("INSTANCE_SHOW_REQUEST_UNDELIVERED error=%s", error)

    def _wait_for_requests(self) -> None:
        handles = (wintypes.HANDLE * 2)(self._stop, self._show)  # Stop comes first so it wins over a request.
        while True:
            result = self._kernel.WaitForMultipleObjects(2, handles, False, INFINITE)
            if result != SHOW_REQUESTED:
                if result != STOPPED:
                    logging.warning("INSTANCE_SHOW_WAIT_FAILED result=%s error=%s", result, ctypes.get_last_error())
                    # Nobody listens any more: without the event a later launch reports that it found no listener.
                    self._kernel.CloseHandle(self._show)
                    self._show = None
                return
            try:
                self._on_show_request()
            except Exception:
                logging.exception("INSTANCE_SHOW_REQUEST_FAILED")
