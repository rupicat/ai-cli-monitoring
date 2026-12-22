"""Watch which app comes to the front on Windows and report the AI service it belongs to."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import threading
import time
from typing import Callable

from monitor_app.service_focus import ServiceFocus, focused_service

from .windows_window_process import declare_window_process_api, window_executable

EVENT_SYSTEM_FOREGROUND = 3
WM_QUIT = 0x0012
START_TIMEOUT, JOIN_TIMEOUT = 8, 5  # seconds


class AppSwitchWatch:
    """Callbacks run on the watch thread, so they must only hand the event to the UI thread."""

    def __init__(self) -> None:
        self.hooked = False
        self._on_switch: Callable[[ServiceFocus], None] | None = None
        self._on_foreground: Callable[[], None] | None = None
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready, self._stopping = threading.Event(), threading.Event()
        self._user = user = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel = kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._callback_type = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
                                                 wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
        message = ctypes.POINTER(wintypes.MSG)
        signatures = [
            (user.SetWinEventHook, [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, self._callback_type,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE),
            (user.UnhookWinEvent, [wintypes.HANDLE], wintypes.BOOL),
            (user.PeekMessageW, [message, wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT], wintypes.BOOL),
            (user.GetMessageW, [message, wintypes.HWND, wintypes.UINT, wintypes.UINT], ctypes.c_int),
            (user.TranslateMessage, [message], wintypes.BOOL),
            (user.DispatchMessageW, [message], ctypes.c_ssize_t),
            (user.PostThreadMessageW, [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
            (user.GetForegroundWindow, [], wintypes.HWND),
            (kernel.GetCurrentThreadId, [], wintypes.DWORD),
        ]
        for function, arguments, result in signatures:
            function.argtypes, function.restype = arguments, result
        declare_window_process_api(user, kernel)

    def start(self, on_switch: Callable[[ServiceFocus], None],
              on_foreground: Callable[[], None] | None = None) -> bool:
        """Report every foreground change whose app could be named, also to apps that are not AI apps.

        Returns False when Windows refused the hook; the monitor then runs without app-switch acknowledgement.
        """
        self.stop()
        if self._thread is not None:
            logging.warning("APP_SWITCH_START_SKIPPED")  # The previous watch thread never finished.
            return False
        self._on_switch, self._on_foreground = on_switch, on_foreground
        self._ready, self._stopping = ready, stopping = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready, stopping), name="AppSwitchWatch", daemon=True)
        self._thread.start()
        ready.wait(START_TIMEOUT)
        return self.hooked

    def stop(self) -> None:
        thread = self._thread
        if thread is None:
            return
        self._on_switch = self._on_foreground = None  # Nothing is reported from here on.
        self._stopping.set()  # A thread that has not reached its message loop yet leaves on its own.
        self._ready.wait(START_TIMEOUT)  # The thread id is published before the watch is ready.
        if thread.is_alive() and self._thread_id and not self._user.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0):
            logging.warning("APP_SWITCH_STOP_FAILED error=%s", ctypes.get_last_error())
        thread.join(timeout=JOIN_TIMEOUT)
        if thread.is_alive():
            logging.warning("APP_SWITCH_THREAD_STUCK")  # It stays recorded, so no second watch runs beside it.
        else:
            self._thread = None

    def _run(self, ready: threading.Event, stopping: threading.Event) -> None:
        hook = None
        try:
            message = wintypes.MSG()
            # Windows delivers the events through this thread's message queue; create it before stop() can post.
            self._user.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            self._thread_id = self._kernel.GetCurrentThreadId()
            callback = self._callback_type(self._foreground_changed)  # Keep a reference while the hook is live.
            hook = self._user.SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, callback,
                                              0, 0, 0)
            if not hook:
                logging.warning("FOREGROUND_HOOK_FAILED error=%s", ctypes.get_last_error())
                return
            self.hooked = True
            ready.set()
            while not stopping.is_set():
                result = self._user.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == 0:
                    break
                if result == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                self._user.TranslateMessage(ctypes.byref(message))
                self._user.DispatchMessageW(ctypes.byref(message))
        except Exception:
            logging.exception("APP_SWITCH_WATCH_FAILED")
        finally:
            if hook:
                self._user.UnhookWinEvent(hook)
            self.hooked = False
            self._thread_id = 0
            ready.set()

    def _foreground_changed(self, _hook, _event, hwnd, *_rest) -> None:
        through = time.time()
        try:
            on_foreground = self._on_foreground  # stop() clears both; read each one just before its call.
            if on_foreground is not None:
                on_foreground()
            path = window_executable(self._user, self._kernel, hwnd)
            on_switch = self._on_switch
            # A window that could not be named (closed already, no access) is neither an AI app nor another app.
            if path and on_switch is not None:
                on_switch(ServiceFocus(focused_service(path, windows=True), through))
        except Exception:
            logging.exception("APP_SWITCH_CALLBACK_FAILED")

    def current_service(self) -> str | None:
        """The AI service in front, or None for another app or one that could not be named."""
        hwnd = self._user.GetForegroundWindow()
        path = window_executable(self._user, self._kernel, hwnd)
        if not path or self._user.GetForegroundWindow() != hwnd:  # it changed while the path was looked up
            return None
        return focused_service(path, windows=True)
