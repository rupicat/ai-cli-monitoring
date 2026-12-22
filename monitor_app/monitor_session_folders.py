"""Project collapsible session folders into visible rows and pages."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace

from monitor_app.monitor_i18n import text
from monitor_app.session_tree import SessionRow


@dataclass(frozen=True)
class FolderControl(SessionRow):
    """A folder header or completed-session toggle in the list."""

    expanded: bool = False
    summary: str = ""


def _folder_summary(rows: list[SessionRow], language: str) -> str:
    counts = Counter("interrupted" if row.interrupted else row.state for row in rows)
    stats = (
        ("working", counts["working"]),
        ("waiting", counts["waiting"] + counts["approval_required"]),
        ("done", counts["done"]),
        ("error", counts["error"]),
        ("interrupted", counts["interrupted"]),
    )
    return " · ".join(text(language, f"session.folder_{state}", count=count)
                      for state, count in stats if count) or text(language, "session.idle")


def fold_session_folders(items: tuple[SessionRow, ...], toggled: set[tuple[str, str]],
                         language: str) -> tuple[SessionRow, ...]:
    """Keep eligible completions together and retain the full folder status in its header."""
    visible: list[SessionRow] = []

    def add_folder(folder: SessionRow, rows: list[SessionRow]) -> None:
        key = folder.folder_key or folder.title
        expanded = ("folder", key) not in toggled
        title = folder.title or text(language, "session.folder")
        visible.append(FolderControl("folder", title, folder_key=key, expanded=expanded,
                                     summary=_folder_summary(rows, language)))
        if not expanded:
            return
        # Keep pinned sessions and parents with visible children in the main list.
        completed = [row for row in rows if row.level == 1 and row.state == "done"
                     and not row.pinned and not row.is_parent]
        if len(completed) < 2:
            visible.extend(rows)
            return
        grouped_ids = {row.session_id for row in completed}
        visible.extend(row for row in rows if row.session_id not in grouped_ids)
        show_completed = ("completed_group", key) in toggled
        visible.append(FolderControl("completed_group", text(language, "session.completed_group", count=len(completed)),
                                     level=1, folder_key=key, expanded=show_completed))
        if show_completed:
            visible.extend(replace(row, level=2) for row in completed)

    folder: SessionRow | None = None
    rows: list[SessionRow] = []
    for item in items:
        if item.state == "folder":
            if folder is not None:
                add_folder(folder, rows)
            folder, rows = item, []
        elif folder is None:
            visible.append(item)
        else:
            rows.append(item)
    if folder is not None:
        add_folder(folder, rows)
    return _fold_subagents(visible, toggled, language)


def _fold_subagents(rows: list[SessionRow], toggled: set[tuple[str, str]],
                    language: str) -> tuple[SessionRow, ...]:
    """Add one collapsed disclosure below each session with recorded child rows."""
    result = []
    ancestors: list[int] = []
    index = 0
    while index < len(rows):
        row = rows[index]
        while ancestors and ancestors[-1] >= row.level:
            ancestors.pop()
        result.append(replace(row, level=row.level + len(ancestors)) if ancestors else row)
        end = index + 1
        if (row.is_parent and row.session_id and end < len(rows)
                and rows[end].is_subagent and rows[end].level == row.level + 1):
            while end < len(rows) and rows[end].level > row.level:
                end += 1
            children = rows[index + 1:end]
            opened = ("subagents", row.session_id) in toggled
            subsessions = sum(child.is_subsession for child in children)
            title = " · ".join(text(language, key, count=count) for key, count in (
                ("session.subsessions_group", subsessions),
                ("session.subagents_group", len(children) - subsessions),
            ) if count)
            result.append(FolderControl(
                "subagents", title,
                level=row.level + len(ancestors) + 1, folder_key=row.session_id,
                expanded=opened, summary=_folder_summary(children, language),
            ))
            if not opened:
                index = end
                continue
            ancestors.append(row.level)
        index += 1
    return tuple(result)


def folder_pages(items: tuple[SessionRow, ...], page_size: int) -> list[tuple[SessionRow, ...]]:
    """Repeat folder and parent context at page breaks without orphaning headers."""
    pages: list[tuple[SessionRow, ...]] = []
    ancestors: list[SessionRow] = []
    page: list[SessionRow] = []
    pending_headers: list[SessionRow] = []
    count = 0
    for item in items:
        ancestors = ancestors[:item.level]
        if isinstance(item, FolderControl):
            is_header = item.expanded
        else:
            is_header = item.state == "folder"
        if is_header:
            pending_headers.append(item)
        else:
            if count == page_size:
                pages.append(tuple(page))
                page = []
                count = 0
            page.extend(pending_headers if page else ancestors)
            pending_headers.clear()
            page.append(item)
            count += 1
        ancestors.append(item)
    if page:
        pages.append(tuple(page))
    return pages or [()]
