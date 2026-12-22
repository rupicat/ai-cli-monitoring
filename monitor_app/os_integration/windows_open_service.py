"""Launch installed Windows AI apps through their registered package or known installer location."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
from uuid import UUID

_APP_IDS = {
    "claude": "Claude_pzs8sxrjxfjjc!Claude",
    "codex": "OpenAI.Codex_2p2nqsd0c76g0!App",
}
_ACTIVATION_MANAGER = UUID("45ba127d-10a8-46ea-8ab7-56ea9078943c")
_ACTIVATION_INTERFACE = UUID("2e941141-7f97-4756-ba1d-9decde894a3d")
_APARTMENT_ALREADY_SET = -2147417850  # RPC_E_CHANGED_MODE
_NO_ERROR_UI = 2


def _activate_package(app_id: str) -> bool:
    library = ctypes.WinDLL("ole32")
    init = library.CoInitializeEx
    init.argtypes, init.restype = [ctypes.c_void_p, wintypes.DWORD], ctypes.c_long
    started = init(None, 2)
    if started < 0 and started != _APARTMENT_ALREADY_SET:
        return False
    instance = ctypes.c_void_p()
    clsid = (ctypes.c_ubyte * 16).from_buffer_copy(_ACTIVATION_MANAGER.bytes_le)
    iid = (ctypes.c_ubyte * 16).from_buffer_copy(_ACTIVATION_INTERFACE.bytes_le)
    factory = library.CoCreateInstance
    factory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p)]
    factory.restype = ctypes.c_long
    try:
        if factory(ctypes.byref(clsid), None, 4, ctypes.byref(iid), ctypes.byref(instance)) < 0:
            return False
        # IUnknown occupies the first three methods. ActivateApplication is the first interface method.
        methods = ctypes.cast(instance, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        release = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(methods[2])
        activate = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                     wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))(methods[3])
        try:
            library.CoAllowSetForegroundWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            library.CoAllowSetForegroundWindow.restype = ctypes.c_long
            library.CoAllowSetForegroundWindow(instance, None)
            pid = wintypes.DWORD()
            return activate(instance, app_id, None, _NO_ERROR_UI, ctypes.byref(pid)) >= 0
        finally:
            release(instance)
    finally:
        if started >= 0:
            library.CoUninitialize()


def open_installed_service(provider: str) -> bool:
    app_id = _APP_IDS.get(provider)
    if app_id is not None:
        return _activate_package(app_id)
    if provider != "antigravity":
        return False
    roots = [
        Path(os.environ["LOCALAPPDATA"]) / "Programs" if os.environ.get("LOCALAPPDATA") else None,
        Path(os.environ["ProgramFiles"]) if os.environ.get("ProgramFiles") else None,
    ]
    for root in roots:
        if root is None:
            continue
        executable = root / "antigravity" / "Antigravity.exe"
        if executable.is_file():
            os.startfile(str(executable))
            return True
    return False
