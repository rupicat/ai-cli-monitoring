"""Validate, store, and load user-supplied desktop pet artwork."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QImageReader

from monitor_app.app_storage import data_directory, resource_directory

STATES = ("idle", "working", "attention", "completed")
ARCHIVE_LIMIT = 8 * 1024 * 1024
MAX_DIMENSION = 512
MAX_FRAMES = 120
DEFAULT_ART = resource_directory() / "assets" / "pets" / "office.png"
DEFAULT_PACK = DEFAULT_ART.with_suffix(".zip")
ART_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}\.(?:png|webp)\Z")


@dataclass(frozen=True)
class PetPack:
    name: str
    images: dict[str, bytes]


def pet_id(value: object) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) else ""


def image_buffer(data: bytes) -> QBuffer:
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    return buffer


def _check_art(data: bytes, extension: str) -> None:
    buffer = image_buffer(data)
    reader = QImageReader(buffer, QByteArray(extension.encode("ascii")))
    reader.setDecideFormatFromContent(False)
    size = reader.size()
    count = reader.imageCount()
    if (not size.isValid() or not 1 <= size.width() <= MAX_DIMENSION
            or not 1 <= size.height() <= MAX_DIMENSION
            or count > MAX_FRAMES or size.width() * size.height() * max(1, count) > 16_000_000):
        raise ValueError("Invalid pet image size or frame count")
    # Decode each declared frame once during validation. Playback only uses these bounded inputs.
    for _ in range(max(1, count)):
        if reader.read().isNull():
            raise ValueError("Invalid pet image")


def read_pack(data: bytes) -> PetPack:
    if len(data) > ARCHIVE_LIMIT:
        raise ValueError("Pet ZIP is too large")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if (not 2 <= len(entries) <= 5 or len(names) != len(entries) or "pet.json" not in names
                    or sum(entry.file_size for entry in entries) > ARCHIVE_LIMIT
                    or any((entry.filename != "pet.json" and not ART_NAME.fullmatch(entry.filename))
                           or stat.S_ISLNK(entry.external_attr >> 16) or entry.flag_bits & 1
                           for entry in entries)):
                raise ValueError("Invalid pet ZIP contents")
            if archive.getinfo("pet.json").file_size > 8192:
                raise ValueError("Pet manifest is too large")
            manifest = json.loads(archive.read("pet.json"))
            if not isinstance(manifest, dict) or type(manifest.get("version")) is not int or manifest["version"] != 1:
                raise ValueError("Unsupported pet manifest")
            name = manifest.get("name")
            images = manifest.get("images")
            if (not isinstance(name, str) or not name.strip() or len(name) > 60 or not name.isprintable()
                    or not isinstance(images, dict) or "idle" not in images or set(images) - set(STATES)
                    or any(not isinstance(path, str) or path not in names - {"pet.json"} for path in images.values())
                    or set(images.values()) != names - {"pet.json"}):
                raise ValueError("Invalid pet manifest")
            art = {}
            for path in set(images.values()):
                art[path] = archive.read(path)
                _check_art(art[path], path.rsplit(".", 1)[1])
            return PetPack(name.strip(), {state: art[path] for state, path in images.items()})
    except (BadZipFile, RuntimeError, NotImplementedError, UnicodeError, RecursionError, OSError) as exc:
        raise ValueError("Unreadable pet ZIP") from exc


def read_archive(path: Path) -> tuple[bytes, PetPack]:
    with path.open("rb") as source:
        data = source.read(ARCHIVE_LIMIT + 1)
    return data, read_pack(data)


def store_pack(data: bytes) -> str:
    """Install a previously validated archive under a content-derived name."""
    key = hashlib.sha256(data).hexdigest()[:32]
    target = data_directory() / "pets" / f"{key}.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
        path = Path(temporary.name)
        try:
            temporary.write(data)
            temporary.close()
            os.replace(path, target)
        finally:
            path.unlink(missing_ok=True)
    return key


def load_pack(key: str) -> PetPack | None:
    if not pet_id(key):
        return None
    try:
        return read_archive(data_directory() / "pets" / f"{key}.zip")[1]
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=1)
def default_pack() -> PetPack | None:
    """Load the bundled artwork once, with the static portrait as the rendering fallback."""
    try:
        return read_archive(DEFAULT_PACK)[1]
    except (OSError, ValueError):
        return None


def export_example(target: Path) -> None:
    if default_pack() is not None:
        target.write_bytes(DEFAULT_PACK.read_bytes())
        return
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    image = QImage(str(DEFAULT_ART)).scaled(MAX_DIMENSION, MAX_DIMENSION, Qt.AspectRatioMode.KeepAspectRatio)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise OSError("Could not load the bundled pet")
    with ZipFile(target, "w") as archive:
        archive.writestr("pet.json", json.dumps({"version": 1, "name": "Office Pet", "images": {"idle": "idle.png"}},
                                                indent=2))
        archive.writestr("idle.png", bytes(buffer.data()))
