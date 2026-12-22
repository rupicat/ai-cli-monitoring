"""Bring an existing Windows AI desktop window to the foreground."""
from __future__ import annotations

import ctypes
from ctypes import wintypes

from monitor_app.service_focus import WINDOWS_SERVICES, focused_service

from .windows_window_process import declare_window_process_api, window_executable

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
SW_RESTORE = 9


def activate_running_service(provider: str) -> bool:
    if provider != "codex" and provider not in WINDOWS_SERVICES.values():
        return False

    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    declare_window_process_api(user, kernel)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    signatures = [
        (user.EnumWindows, [callback_type, wintypes.LPARAM], wintypes.BOOL),
        (user.IsWindowVisible, [wintypes.HWND], wintypes.BOOL),
        (user.IsIconic, [wintypes.HWND], wintypes.BOOL),
        (user.GetWindowLongW, [wintypes.HWND, ctypes.c_int], wintypes.LONG),
        (user.ShowWindowAsync, [wintypes.HWND, ctypes.c_int], wintypes.BOOL),
        (user.SetForegroundWindow, [wintypes.HWND], wintypes.BOOL),
    ]
    for function, arguments, result in signatures:
        function.argtypes, function.restype = arguments, result

    visible = minimized = None

    @callback_type
    def select_window(hwnd, _data):
        nonlocal visible, minimized
        if not user.IsWindowVisible(hwnd):
            return True
        if user.GetWindowLongW(hwnd, GWL_EXSTYLE) & (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE):
            return True
        if focused_service(window_executable(user, kernel, hwnd), windows=True) != provider:
            return True
        if user.IsIconic(hwnd):
            if minimized is None:
                minimized = hwnd
            return True
        visible = hwnd
        return False

    user.EnumWindows(select_window, 0)
    if visible is not None:
        return bool(user.SetForegroundWindow(visible))
    if minimized is None or not user.ShowWindowAsync(minimized, SW_RESTORE):
        return False
    return bool(user.SetForegroundWindow(minimized))
