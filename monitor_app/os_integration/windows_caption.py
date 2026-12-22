"""Match the Windows title bar of the options window to the monitor theme."""
from __future__ import annotations

import ctypes

DWMWA_TRANSITIONS_FORCEDISABLED = 3
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR, DWMWA_CAPTION_COLOR, DWMWA_TEXT_COLOR = 34, 35, 36

Rgb = tuple[int, int, int]  # 0-255 per channel


def paint_caption(window_handle: int, *, dark: bool, border: Rgb, background: Rgb, text: Rgb) -> None:
    """Raises AttributeError or OSError where the desktop window manager is not available."""
    hwnd = ctypes.c_void_p(window_handle)
    set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
    transitions_disabled = ctypes.c_int(1)
    dark_mode = ctypes.c_int(dark)
    set_attribute(hwnd, DWMWA_TRANSITIONS_FORCEDISABLED,
                  ctypes.byref(transitions_disabled), ctypes.sizeof(transitions_disabled))
    set_attribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark_mode), ctypes.sizeof(dark_mode))
    # Windows 11 supports explicit caption colors; older versions keep the native theme.
    colors = ((DWMWA_BORDER_COLOR, border), (DWMWA_CAPTION_COLOR, background), (DWMWA_TEXT_COLOR, text))
    for attribute, (red, green, blue) in colors:
        color = ctypes.c_uint32(red | (green << 8) | (blue << 16))
        set_attribute(hwnd, attribute, ctypes.byref(color), ctypes.sizeof(color))
