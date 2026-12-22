"""Put a Windows window back above other apps' windows without activating it."""
from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

HWND_TOPMOST = -1
KEEP_PLACE_AND_FOCUS = 0x0213  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_NOOWNERZORDER
MOUSE_BUTTONS = (1, 2, 4)  # VK_LBUTTON, VK_RBUTTON, VK_MBUTTON: the physical buttons, also when swapped


def restore_topmost(window_handle: int) -> None:
    """Does nothing for a hidden or minimized window, or while a mouse button is down."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetAsyncKeyState.argtypes, user.GetAsyncKeyState.restype = [ctypes.c_int], ctypes.c_short
    user.IsWindowVisible.argtypes, user.IsWindowVisible.restype = [wintypes.HWND], wintypes.BOOL
    user.IsIconic.argtypes, user.IsIconic.restype = [wintypes.HWND], wintypes.BOOL
    user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, wintypes.UINT]
    user.SetWindowPos.restype = wintypes.BOOL
    # Restacking would interrupt a drag the user is making in another app.
    if any(user.GetAsyncKeyState(button) & 0x8000 for button in MOUSE_BUTTONS):
        return
    window = wintypes.HWND(window_handle)
    if not user.IsWindowVisible(window) or user.IsIconic(window):
        return
    if not user.SetWindowPos(window, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0, KEEP_PLACE_AND_FOCUS):
        logging.warning("TOPMOST_RESTORE_FAILED error=%s", ctypes.get_last_error())
