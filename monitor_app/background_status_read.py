"""Coordinate background reads of monitor status snapshots."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from concurrent.futures import Future, ThreadPoolExecutor


class BackgroundStatusRead:
    """Coalesce reads and discard results from outdated revisions."""

    def __init__(self) -> None:
        self.pending: tuple[Future, tuple[tuple, int]] | None = None
        self.stamp: tuple[tuple, int] | None = None

    def poll(self, executor: ThreadPoolExecutor, stamp: tuple, reader: Callable, *args, revision: int = 0, **kwargs):
        key = (stamp, revision)
        updated = None
        if self.pending is not None and self.pending[0].done():
            future, requested = self.pending
            self.pending = None
            try:
                result = future.result()
            except OSError as exc:
                from logging import debug

                debug("STATUS_FILE_READ_RETRY: %s", exc)
            else:
                if requested[1] == revision:
                    self.stamp, updated = requested, result
        if self.pending is None and key != self.stamp:
            self.pending = executor.submit(reader, *args, **kwargs), key
        return updated
