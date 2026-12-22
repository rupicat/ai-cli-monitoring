"""Play the configured service and usage limit notification sounds."""
from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from threading import Event
import wave

from monitor_app.app_storage import resource_directory


SOUND_PROVIDERS = {"codex": "Codex", "claude": "Claude", "antigravity": "Antigravity"}
SOUND_KINDS = ("completion", "low", "reset")


def sound_key(provider: str, kind: str) -> str:
    return provider if kind == "completion" else f"{provider}_{kind}"


_SOUND_KEYS = {sound_key(provider, kind) for provider in SOUND_PROVIDERS for kind in SOUND_KINDS}


def normalize_sound_files(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        key: path
        for key, path in value.items()
        if key in _SOUND_KEYS
        and isinstance(path, str)
        and chr(0) not in path
        and Path(path).is_absolute()
        and Path(path).suffix.lower() == ".wav"
    }


def wav_duration(path: Path) -> float:
    if path.suffix.lower() != ".wav":
        raise ValueError("A WAV file is required.")
    with wave.open(str(path), "rb") as wav:
        frames = wav.getnframes()
        if not frames or not wav.readframes(1):
            raise ValueError("The WAV file is empty.")
        return frames / wav.getframerate()


def _play_macos_wav(path: Path, duration: float, closing: Event) -> None:
    with subprocess.Popen(["/usr/bin/afplay", str(path)], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as player:
        if closing.wait(duration):
            player.terminate()
        try:
            status = player.wait(timeout=2)
        except subprocess.TimeoutExpired:
            player.kill()
            raise
        if status and not closing.is_set():
            raise OSError(f"afplay exited with status {status}")


def _play_windows_wav(path: Path, duration: float, closing: Event) -> None:
    import winsound

    winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    if closing.wait(duration):
        winsound.PlaySound(None, 0)


def play_alert_sound(key: str, custom_path: str, closing: Event) -> None:
    play = _play_macos_wav if sys.platform == "darwin" else _play_windows_wav

    default_path = resource_directory() / "assets" / "sounds" / f"{key}.wav"
    paths = (Path(custom_path), default_path) if custom_path else (default_path,)
    for path in paths:
        if closing.is_set():
            return
        try:
            duration = wav_duration(path)
            play(path, duration, closing)
        except (OSError, ValueError, EOFError, RuntimeError, subprocess.SubprocessError, wave.Error):
            logging.warning("ALERT_SOUND_FAILED key=%s using_default=%s", key, path == default_path)
            continue
        return
