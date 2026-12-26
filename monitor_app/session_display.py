"""Decide how session rows look: dot and badge states, activity text, attention rows and row shading."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from monitor_app.monitor_i18n import DEFAULT_LANGUAGE, text
from monitor_app.session_tree import SessionRow

if TYPE_CHECKING:
    from monitor_app.antigravity_hook import AntigravityStatus
    from monitor_app.claude_status import ClaudeStatus


# 작업 중과 승인 대기는 점멸, 완료·오류는 고정 표시.
DOT_STYLES = {  # 상태: (채움 여부, 색, 애니메이션 주기 초)
    "working": (True, "accent", 1.6),
    "approval_required": (True, "low", 0.9),
    "waiting": (True, "low", 0.9),
    "done": (True, "action", 0.0),
    "error": (True, "low", 0.0),
    "idle": (False, "muted", 0.0),
}
SESSION_STATES = frozenset((*DOT_STYLES, "folder"))

PIN_RED, PIN_NEEDLE = "#e5484d", "#a7adb5"


def activity_text(state: str, updated_at: float, waiting_label: str, language: str = DEFAULT_LANGUAGE) -> str:
    if not updated_at:
        return text(language, "session.working") if state == "working" else ""
    seconds = max(0, time.time() - updated_at)
    age = ""
    if seconds >= 3600:
        age = text(language, "session.age_hours", count=int(seconds // 3600))
    elif seconds >= 60:
        age = text(language, "session.age_minutes", count=int(seconds // 60))
    if state == "working":
        return text(language, "session.working_age", age=age) if age else text(language, "session.working")
    if state == "waiting":
        return text(language, "session.waiting_age" if age else "session.waiting_now",
                    request=text(language, waiting_label), age=age)
    if state == "approval_required":
        return text(language, f"session.{state}")
    if state in ("done", "error"):
        return text(language, "session.done_age" if age else "session.done_now", age=age)
    return text(language, "session.active_age" if age else "session.active_now", age=age)


def idle_reason_text(reason: str, language: str) -> str:
    if reason in ("quota_exhausted", "rate_limited", "resume_check"):
        return text(language, f"session.{reason}")
    return ""


def compact_session_badge(items: tuple[SessionRow, ...], colors: dict[str, str],
                          language: str) -> tuple[str, str, str]:
    """Summarize visible session states without reading any session titles."""
    groups = {state: set() for state in ("waiting", "working", "done", "error")}
    for row in items:
        state = "waiting" if row.state == "approval_required" else row.state
        if row.session_id and not row.is_internal and state in groups:
            groups[state].add(row.session_id)
    active = [(state, len(ids)) for state, ids in groups.items() if ids]
    labels = [text(language, f"session.compact_{state}", count=count) for state, count in active]
    lines = [" · ".join(labels)] if labels else []
    for reason in ("resume_check", "quota_exhausted", "rate_limited"):
        ids = {row.session_id for row in items
               if row.session_id and not row.is_internal and row.state == "idle" and row.idle_reason == reason}
        if ids:
            label = idle_reason_text(reason, language)
            lines.append(f"{label} ({len(ids)})" if len(ids) > 1 else label)
    if not lines:
        return "idle", text(language, "session.idle"), colors["muted"]
    return active[0][0] if active else "idle", "\n".join(lines), colors["text"] if active else colors["muted"]


def attention_rows(items: tuple[SessionRow, ...]) -> tuple[SessionRow, ...]:
    return tuple(item for item in items if item.state in ("waiting", "approval_required"))


def mix_color(first: str, second: str, amount: float) -> str:
    a_rgb = [int(first[i:i + 2], 16) for i in (1, 3, 5)]
    b_rgb = [int(second[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in zip(a_rgb, b_rgb))


# 줄 배경은 테마 배경에 글자색을 이 비율로 섞음.
ROW_SURFACE_STRENGTH = {"folder": 0, "folder_header": .10, "completed_group": .06, "session": .04}
ROW_OUTLINE_STRENGTH = .13


def _short_name(name: str) -> str:
    return name[:15] + "…" if len(name) > 16 else name


def ag_badge_appearance(st: AntigravityStatus, c: dict[str, str], language: str = DEFAULT_LANGUAGE) -> tuple[str, str, str]:
    """(동그라미 상태, 글자, 글자색). 작업 중은 글자 없이 점멸 동그라미 + 이름."""
    name = _short_name(st.latest_title)
    busy = st.working_count + st.waiting_count
    if st.waiting_count:
        label = (f"{text(language, 'session.approval_required')} · {name}" if st.waiting_count == 1 and name
                 else text(language, "session.approvals", count=st.waiting_count))
        return "waiting", label, c["low"]
    if busy and st.unread_done_count:
        return "working", text(language, "session.review_done", count=st.unread_done_count), c["action"]
    if st.working_count:
        label = name if st.working_count == 1 and name else text(language, "session.total_active", count=st.working_count)
        return "working", label, c["text"]
    if st.unread_done_count:
        state = "error" if st.latest_error else "done"
        fg = c["low"] if st.latest_error else c["action"]
        if st.unread_done_count == 1:
            label = name or text(language, "session.error" if st.latest_error else "session.done")
        else:
            label = text(language, "session.total_done", count=st.unread_done_count) + (f" · {name}" if name else "")
        return state, label, fg
    return "idle", text(language, "session.idle"), c["muted"]


def cl_badge_appearance(st: ClaudeStatus, c: dict[str, str], language: str = DEFAULT_LANGUAGE) -> tuple[str, str, str]:
    name = _short_name(st.latest_title)
    busy = st.working_count + st.waiting_count
    if st.waiting_count:
        label = (f"{text(language, 'session.approval_required')} · {name}" if st.waiting_count == 1 and name
                 else text(language, "session.approvals", count=st.waiting_count))
        return "waiting", label, c["low"]
    if busy and st.unread_done_count:
        return "working", text(language, "session.review_done", count=st.unread_done_count), c["action"]
    if st.working_count:
        label = name if st.working_count == 1 and name else text(language, "session.total_active", count=st.working_count)
        return "working", label, c["text"]
    if st.unread_done_count:
        label = (name or text(language, "session.done")) if st.unread_done_count == 1 else text(language, "session.total_done", count=st.unread_done_count) + (f" · {name}" if name else "")
        return "done", label, c["action"]
    return "idle", text(language, "session.idle"), c["muted"]
