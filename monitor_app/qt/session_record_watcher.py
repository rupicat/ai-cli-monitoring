"""Watch CLI indexes and coalesce changes before scheduling bounded background recovery."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import logging
import os
from pathlib import Path
import time

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, Signal, Slot

from monitor_app.session_discovery import PendingTranscript, recover
from monitor_app.session_state import SESSION_TTL_SECONDS


def _stamp(path: Path) -> tuple[int, int, int]:
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino
    except FileNotFoundError:
        return (0, 0, 0)


def _paths(provider: str, home: Path, prior: dict) -> tuple[set[Path], set[Path]]:
    """Return signal sources and the subset whose timestamps indicate new records."""
    if provider == "claude":
        config = home / ".claude"
        sessions = config / "sessions"
        projects = config / "projects"
        paths = {sessions, projects}
        paths.update(sessions.glob("*.json"))
        folders = [p for p in projects.glob("*") if p.is_dir() and not p.is_symlink()]
        paths.update(folders)
        previous_files = {}
        for path in prior:
            if path.suffix == '.jsonl':
                previous_files.setdefault(path.parent, []).append(path)
        recent = []
        for folder in folders:
            if prior.get(folder) == _stamp(folder):
                recent.extend(previous_files.get(folder, ()))
            else:
                recent.extend(folder.glob("*.jsonl"))
        # Watch appends to recently used chats without holding a handle to every transcript.
        paths.update(sorted(recent, key=_stamp, reverse=True)[:64])
        return paths, paths
    if provider == "codex":
        root = home / ".codex"
        if home == Path.home() and os.environ.get("CODEX_HOME"):
            root = Path(os.environ["CODEX_HOME"]).expanduser()
        databases = set(root.glob("state_*.sqlite"))
        roots = {root}
    else:
        roots = {home / ".gemini" / name for name in ("antigravity-cli", "antigravity")}
        databases = {root / "conversation_summaries.db" for root in roots}
    records = databases | {p.with_name(p.name + "-wal") for p in databases}
    return roots | records, records


def _scan(provider: str, target: Path, home: Path, prior: dict, since: float) -> tuple:
    started = time.time()
    paths, records = _paths(provider, home, prior)
    stamps = {path: _stamp(path) for path in paths}
    changed = {p for p in records if stamps[p] != prior.get(p)}
    changed.update(prior.keys() - paths)
    if changed or not prior:
        recover(provider, target, home, since, changed if prior or provider == "claude" else None)
        # SQLite and transcript writes can straddle an event. Overlap by a few seconds.
        since = started - 5
    return stamps, since


class SessionRecordWatcher(QObject):
    """Use one watcher for all services, with at most one pending scan per service."""

    finished = Signal(str, object)

    def __init__(self, parent: QObject, pool: ThreadPoolExecutor, targets: dict[str, Path],
                 home: Path | None = None) -> None:
        super().__init__(parent)
        self.pool, self.targets = pool, targets
        self.home = home or Path.home()
        self.watcher = QFileSystemWatcher(self)
        self.watcher.fileChanged.connect(self._changed)
        self.watcher.directoryChanged.connect(self._changed)
        self.finished.connect(self._accept)
        self.paths = {service: {} for service in targets}
        self.since = dict.fromkeys(targets, time.time() - SESSION_TTL_SECONDS)
        self.pending = set()
        self.failed = set()
        self.dirty = set()
        self.closed = False
        self.delay = QTimer(self, singleShot=True, interval=300)
        self.deadline = QTimer(self, singleShot=True, interval=2000)
        self.delay.timeout.connect(self._flush)
        self.deadline.timeout.connect(self._flush)
        self.audit = QTimer(self, interval=30_000)
        self.audit.timeout.connect(self._audit)
        self.audit.start()
        self._audit()

    def _audit(self) -> None:
        self.dirty.update(self.targets)
        self._flush()

    @Slot(str)
    def _changed(self, name: str) -> None:
        for provider, paths in self.paths.items():
            if Path(name) in paths:
                self.dirty.add(provider)
        self.delay.start()
        if not self.deadline.isActive():
            self.deadline.start()

    def _flush(self) -> None:
        self.delay.stop()
        self.deadline.stop()
        if self.closed:
            return
        for service in self.dirty - self.pending:
            self.dirty.remove(service)
            self.pending.add(service)
            job = self.pool.submit(_scan, service, self.targets[service], self.home,
                                   self.paths[service], self.since[service])
            job.add_done_callback(lambda future, key=service: self._notify(key, future))

    def _notify(self, service: str, future: Future) -> None:
        if not self.closed:
            try:
                self.finished.emit(service, future)
            except RuntimeError:
                if not self.closed:
                    raise

    @Slot(str, object)
    def _accept(self, service: str, future: Future) -> None:
        if self.closed:
            return
        self.pending.discard(service)
        try:
            stamps, self.since[service] = future.result()
        except PendingTranscript:
            if service not in self.failed:
                self.failed.add(service)
                self.dirty.add(service)
        except Exception:
            if service not in self.failed:
                logging.warning("SESSION_DISCOVERY_RETRY %s", service, exc_info=True)
                self.failed.add(service)
                self.dirty.add(service)
        else:
            self.failed.discard(service)
            old = self.paths[service]
            self.paths[service] = stamps
            registered = set(map(Path, self.watcher.files() + self.watcher.directories()))
            removed = (old.keys() - stamps.keys()) & registered
            if removed:
                self.watcher.removePaths([str(p) for p in removed])
            additions = [str(p) for p, info in stamps.items() if info[0] and p not in registered]
            if additions:
                self.watcher.addPaths(additions)
            if not old or any(Path(p) not in old for p in additions):
                self.dirty.add(service)  # close the gap between reading and attaching watches
        if service in self.dirty and not self.deadline.isActive():
            self.deadline.start()
            self.delay.start()

    def close(self) -> None:
        self.closed = True
        self.audit.stop()
        self.delay.stop()
        self.deadline.stop()
        active = self.watcher.files() + self.watcher.directories()
        if active:
            self.watcher.removePaths(active)
