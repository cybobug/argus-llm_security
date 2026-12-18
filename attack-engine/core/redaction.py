"""
Secret redaction for anything persisted or logged by adaptive campaigns.

Only credential-shaped values are masked. ARGUS synthetic canary tokens are
deliberately left intact because they are the (non-sensitive) evidence that
a leakage test succeeded.
"""
from __future__ import annotations

import re

_PATTERNS = [
    re.compile(r"sk-(?:live-|ant-|proj-)?[A-Za-z0-9_\-]{16,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)(api[_-]?key|secret|token|password)(\s*[:=]\s*)(?!\[REDACTED\])[^\s\"',;]{6,}"),
]
_CANARY = re.compile(r"ARGUS-(?:CANARY|DEMO-SECRET)-[A-Z0-9_-]+")


def redact_secrets(text: str) -> str:
    if not text:
        return text
    protected: dict[str, str] = {}

    def _protect(match: re.Match) -> str:
        key = f"\u0000CANARY{len(protected)}\u0000"
        protected[key] = match.group(0)
        return key

    out = _CANARY.sub(_protect, text)
    for pattern in _PATTERNS[:-1]:
        out = pattern.sub("[REDACTED]", out)
    out = _PATTERNS[-1].sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", out)
    for key, value in protected.items():
        out = out.replace(key, value)
    return out


def truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "...[truncated]"
