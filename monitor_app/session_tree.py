"""Build folder-first session trees and preserve recorded parent relationships."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Iterable

from monitor_app.session_state import SUBAGENT_COMPLETION_SECONDS


@dataclass(frozen=True)
class SessionRow:
    """One line of the list; level is the number of indentation steps.

    state: working / waiting / done / error / idle, or "folder" for a folder-name header."""
    state: str
    title: str = ""
    prompt: str = ""
    model: str = ""
    updated_at: float = 0.0
    level: int = 0
    started_at: float = 0.0
    session_id: str = ""
    pinned: bool = False
    is_parent: bool = False
    context_percent: int | None = None
    is_subagent: bool = False
    folder_key: str = ""
    reply_preview: str = ""
    start_preview: str = ""
    interrupted: bool = False
    is_internal: bool = False
    is_subsession: bool = False
    idle_reason: str = ""


@dataclass(frozen=True)
class SessionCandidate:
    """A session before tree building."""
    group_key: str
    folder: str
    row: SessionRow
    active: bool
    parent_id: str = ""
    visible_with_parent: bool = False
    completed: bool = False

    def terminal_subagent_expired(self, now: float) -> bool:
        return (bool(self.parent_id and self.parent_id != self.row.session_id)
                and (self.completed or self.row.interrupted)
                and now - self.row.updated_at >= SUBAGENT_COMPLETION_SECONDS)


def display_name(label: str) -> str:
    return label.strip()


def build_folder_rows(candidates: Iterable[SessionCandidate], pinned: tuple[str, ...], *, now: float) -> list[SessionRow]:
    """Group sessions by folder, with recorded subagents beneath their parents."""
    by_id = {candidate.row.session_id: candidate for candidate in candidates}
    expired = {sid: candidate.parent_id for sid, candidate in by_id.items()
               if candidate.terminal_subagent_expired(now)}
    for sid in expired:
        del by_id[sid]
    for sid, candidate in by_id.items():
        parent = candidate.parent_id
        if parent in expired:
            # Keep active descendants visible under the nearest remaining ancestor.
            seen = {sid}
            while parent in expired and parent not in seen:
                seen.add(parent)
                parent = expired[parent]
            by_id[sid] = replace(candidate, parent_id="" if parent in seen else parent)
    pin_order = {sid: index for index, sid in enumerate(pinned)}
    visible: set[str] = set()
    for sid, candidate in by_id.items():
        if candidate.active or sid in pin_order:
            while sid in by_id and sid not in visible:
                visible.add(sid)
                sid = by_id[sid].parent_id

    dependent: dict[str, list[str]] = {}
    for sid, candidate in by_id.items():
        if candidate.visible_with_parent and candidate.parent_id:
            dependent.setdefault(candidate.parent_id, []).append(sid)
    pending_visibility = list(visible)
    while pending_visibility:
        for child in dependent.get(pending_visibility.pop(), ()):
            if child not in visible:
                visible.add(child)
                pending_visibility.append(child)

    # Each child has one parent. Reject an edge that would close a cycle.
    parents: dict[str, str] = {}
    for sid, candidate in by_id.items():
        parent = candidate.parent_id
        if sid not in visible or parent not in visible:
            continue
        ancestor = parent
        while ancestor in parents:
            ancestor = parents[ancestor]
        if ancestor != sid:
            parents[sid] = parent

    folders: dict[str, list[SessionCandidate]] = {}
    children: dict[str, list[SessionCandidate]] = {}
    for sid, candidate in by_id.items():
        if sid not in visible:
            continue
        if sid in parents:
            children.setdefault(parents[sid], []).append(candidate)
        else:
            folders.setdefault(candidate.group_key, []).append(candidate)

    def rank(candidate: SessionCandidate) -> tuple[int, float, str]:
        row = candidate.row
        return (pin_order.get(row.session_id, len(pin_order)),
                row.started_at or float("inf"), row.session_id)

    rows = []
    for group in sorted(folders):
        roots = sorted(folders[group], key=rank)
        folder = next((candidate.folder for candidate in folders[group] if candidate.folder), "")
        rows.append(SessionRow(state="folder", title=folder, folder_key=group))
        pending = [(root, 1) for root in reversed(roots)]
        while pending:
            candidate, level = pending.pop()
            sid = candidate.row.session_id
            rows.append(replace(candidate.row, level=level,
                                pinned=sid in pin_order, is_parent=sid in children,
                                is_subagent=bool(candidate.parent_id and candidate.parent_id != sid)))
            pending.extend((child, level + 1) for child in reversed(sorted(children.get(sid, ()), key=rank)))
    return rows
