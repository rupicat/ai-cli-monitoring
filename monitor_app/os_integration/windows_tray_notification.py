"""Send a silent Windows notification from the monitor's Qt tray icon."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w


class NotifyIconData(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("window", w.HWND), ("icon_id", w.UINT), ("flags", w.UINT),
        ("callback", w.UINT), ("icon", w.HICON), ("tip", w.WCHAR * 128), ("state", w.DWORD),
        ("state_mask", w.DWORD), ("message", w.WCHAR * 256), ("timeout", w.UINT),
        ("title", w.WCHAR * 64), ("info_flags", w.DWORD), ("guid", c.c_byte * 16),
        ("balloon_icon", w.HICON),
    ]


def show_silent_notification(title: str, message: str) -> bool:
    """Keep the tray message silent while the monitor plays its alert sequence."""
    user = c.windll.user32
    data = NotifyIconData()
    callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, c.c_int)
    user.EnumThreadWindows.argtypes = (w.DWORD, callback, w.LPARAM)

    @callback
    def find_tray(window, _unused):
        name = c.create_unicode_buffer(40)
        user.GetWindowTextW(window, name, len(name))
        if name.value == "QTrayIconMessageWindow":
            data.window = window
            return False
        return True

    # Qt's Windows tray plugin registers this message window and uses icon ID 0.
    # Search only the monitor's UI thread, including after Explorer recreates the icon.
    thread = c.windll.kernel32.GetCurrentThreadId
    thread.restype = w.DWORD
    user.EnumThreadWindows(thread(), find_tray, 0)
    if not data.window:
        return False
    data.size = c.sizeof(data)
    data.flags = 0x10  # NIF_INFO
    data.info_flags = 0x01 | 0x10  # NIIF_INFO | NIIF_NOSOUND
    data.title = title.encode("utf-16-le")[:126].decode("utf-16-le", errors="ignore")
    data.message = message.encode("utf-16-le")[:510].decode("utf-16-le", errors="ignore")
    data.timeout = 10_000
    notify = c.windll.shell32.Shell_NotifyIconW
    notify.argtypes = (w.DWORD, c.POINTER(NotifyIconData))
    notify.restype = w.BOOL
    return bool(notify(1, c.byref(data)))  # NIM_MODIFY
