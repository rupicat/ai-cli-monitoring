"""Classify Codex and Antigravity stop reasons without keeping provider error text."""
from __future__ import annotations

import re


_ANTIGRAVITY_QUOTA = re.compile(
    r"\b(?:you(?: have|'ve)? (?:hit|reached|exceeded|exhausted) (?:your|the) "
    r"(?:(?:weekly|daily|monthly|5[ -]hour|7[ -]day|usage|subscription|plan|model) )?(?:quota|limit)"
    r"|(?:weekly|daily|monthly|5[ -]hour|7[ -]day|usage|subscription|plan|model) (?:quota|limit)"
    r" (?:has been |is )?(?:exhausted|exceeded|reached)|out of ai credits)\b"
)
_REQUEST_LIMIT = re.compile(r"\b(?:too many requests|rate[ _-]?limit(?:ed|ing)?(?:[ _-](?:exceeded|reached))?|request limit)\b")
_AMBIGUOUS_LIMIT = re.compile(r"\b(?:429|resource[ _]exhausted|quota exceeded)\b")


def codex_limit_reason(value: object) -> str:
    if isinstance(value, str):
        code = value.replace("_", "").casefold()
        if code == "usagelimitexceeded":
            return "quota_exhausted"
        if code == "ratelimitexceeded":
            return "rate_limited"
    return ""


def antigravity_limit_reason(*messages: object) -> str | None:
    """Return an idle reason, or None for a non-limit diagnostic."""
    diagnostic = " ".join(message[:2000] for message in messages if isinstance(message, str)).casefold()
    diagnostic = " ".join(diagnostic.replace(chr(8217), "'").split())
    if _ANTIGRAVITY_QUOTA.search(diagnostic):
        return "quota_exhausted"
    if _REQUEST_LIMIT.search(diagnostic):
        return "rate_limited"
    if not diagnostic or _AMBIGUOUS_LIMIT.search(diagnostic):
        return ""
    return None
