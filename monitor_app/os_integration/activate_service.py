"""Request foreground activation of a running AI desktop app."""
from __future__ import annotations

import logging
import sys


def activate_service(provider: str) -> bool:
    """Return whether the system accepted an activation request for the provider."""
    try:
        if sys.platform == "win32":
            from .windows_activate_service import activate_running_service
        elif sys.platform == "darwin":
            from .macos_activate_service import activate_running_service
        else:
            return False
        return activate_running_service(provider)
    except Exception:
        logging.exception("SERVICE_ACTIVATION_FAILED provider=%s", provider)
        return False
