"""Read model quota snapshots from the Antigravity CLI."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from monitor_app.cli_discovery import PROBE_ENV, cli_environment

_COMMAND_TIMEOUT = 30.0
_CANCEL_INTERVAL = 0.25
_CLEANUP_TIMEOUT = 1.0

# Bucket IDs are independent of the CLI's display names and output order.
_BUCKETS = {
    "gemini-5h": ("gemini", "5h", 300),
    "gemini-weekly": ("gemini", "weekly", 10080),
    "3p-5h": ("claude_gpt", "5h", 300),
    "3p-weekly": ("claude_gpt", "weekly", 10080),
}


@dataclass(frozen=True)
class AntigravityQuota:
    group: str
    duration_minutes: int
    remaining_percent: int
    reset_at: float | None


def _reset_timestamp(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    # Python 3.10 requires three or six fractional digits.
    value = re.sub(r"\.(\d+)(?=[+-])", lambda match: "." + match[1][:6].ljust(6, "0"), value)
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def parse_antigravity_usage(data: object) -> list[AntigravityQuota]:
    """Read the supported quota buckets from a decoded `agy usage --json` result."""
    command = data.get("command") if isinstance(data, dict) else None
    if not isinstance(command, dict) or command.get("name") != "usage":
        return []
    payload = command.get("data")
    groups = payload.get("groups") if isinstance(payload, dict) else None
    if not isinstance(groups, list):
        return []

    quotas: dict[str, AntigravityQuota] = {}
    for group in groups:
        buckets = group.get("buckets") if isinstance(group, dict) else None
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict) or bucket.get("disabled") is True:
                continue
            bucket_id = bucket.get("id")
            if not isinstance(bucket_id, str) or bucket_id not in _BUCKETS:
                continue
            group_key, window, duration = _BUCKETS[bucket_id]
            fraction = bucket.get("remaining_fraction")
            if bucket.get("window") != window or type(fraction) not in (int, float) or not 0 <= fraction <= 1:
                continue
            quotas.setdefault(bucket_id, AntigravityQuota(
                group_key, duration, round(100 * fraction), _reset_timestamp(bucket.get("reset_time")),
            ))
    return [quotas[bucket_id] for bucket_id in _BUCKETS if bucket_id in quotas]


def _agy_executable(env: dict[str, str]) -> str | None:
    path = env.get("PATH", os.defpath)
    # Select the native Windows executable to avoid invoking a batch-file shell.
    executable = shutil.which("agy.exe" if os.name == "nt" else "agy", path=path)
    if executable is not None:
        return os.path.abspath(executable)
    if os.name == "nt" and (local_app_data := env.get("LOCALAPPDATA")):
        candidate = Path(local_app_data) / "agy" / "bin" / "agy.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _run_usage_command(executable: str, cwd: str, env: dict[str, str], cancel: Event | None) -> bytes:
    if cancel is not None and cancel.is_set():
        return b""
    process = subprocess.Popen(
        [executable, "usage", "--json"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        cwd=cwd, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        start_new_session=os.name != "nt",
    )

    deadline = time.monotonic() + _COMMAND_TIMEOUT
    while cancel is None or not cancel.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            stdout, _ = process.communicate(timeout=remaining if cancel is None else min(remaining, _CANCEL_INTERVAL))
        except subprocess.TimeoutExpired:
            continue
        except OSError:
            break
        if process.returncode != 0 or (cancel is not None and cancel.is_set()):
            return b""
        return stdout

    try:
        if os.name == "nt":
            process.kill()  # The app's Windows job also covers descendants at app shutdown.
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        process.communicate(timeout=_CLEANUP_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return b""


def fetch_antigravity_usage(*, cancel: Event | None = None) -> list[AntigravityQuota]:
    """Run the noninteractive Antigravity CLI usage command with cached sign-in."""
    if cancel is not None and cancel.is_set():
        return []
    env = {**cli_environment(), PROBE_ENV: "1", "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}
    executable = _agy_executable(env)
    if executable is None:
        return []
    try:
        with TemporaryDirectory(prefix="ai-cli-monitor-agy-", ignore_cleanup_errors=True) as cwd:
            stdout = _run_usage_command(executable, cwd, env, cancel)
        return parse_antigravity_usage(json.loads(stdout)) if stdout else []
    except (OSError, ValueError, RecursionError):
        return []
