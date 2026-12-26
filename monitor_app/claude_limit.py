"""Classify Claude failures from provider diagnostics without storing error text."""
from __future__ import annotations

import re

_QUOTA_EXHAUSTED = re.compile(
    r"\b(?:you(?: have|'ve)?\s+(?:hit|reached|exceeded)\s+(?:your|the)\s+"
    r"(?:(?:weekly|daily|monthly|session|[57][ -](?:hour|day)|usage|subscription|spending)\s+)?limit"
    r"|(?:usage|subscription|weekly|daily|monthly|spending)\s+limit\s+(?:reached|exceeded|exhausted)"
    r"|out of extra usage)\b",
    re.IGNORECASE,
)


def claude_limit_reason(error: object, *messages: object) -> str:
    if error not in ("rate_limit", "rate_limit_error"):
        return ""
    if any(_QUOTA_EXHAUSTED.search(message[:2000].replace(chr(8217), "'"))
           for message in messages if isinstance(message, str)):
        return "quota_exhausted"
    return "rate_limited"
