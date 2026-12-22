"""Prepare the execution environment for local CLI tools."""
from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Mapping


PROBE_ENV = "AI_CLI_MONITOR_PROBE"

def cli_environment(environ: Mapping[str, str] | None = None, *, home: Path | None = None) -> dict[str, str]:
    env = dict(os.environ if environ is None else environ)
    if sys.platform == "darwin":
        user_home = Path.home() if home is None else home
        # Finder does not run a login shell. Keep its PATH and append known CLI install locations.
        current = (env.get("PATH") or os.defpath).split(os.pathsep)
        extra = (str(user_home / ".local" / "bin"), "/usr/local/bin", "/opt/homebrew/bin")
        env["PATH"] = os.pathsep.join(dict.fromkeys(path for path in (*current, *extra) if path))
    return env
