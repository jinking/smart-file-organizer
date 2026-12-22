"""Privacy policy: redact detected secrets before any remote model/OCR input.

This is a best-effort filter (docs/02 §4: 不保证自动脱敏完全可靠). It is
deterministic, local, and never logs the matched value.
"""
from __future__ import annotations

import re

POLICY_VERSION = "privacy-v1"

_KEY_VALUE = re.compile(
    r"(?i)((?:api[_-]?key|access[_-]?token|secret[_-]?key|client[_-]?secret|password|passwd|pwd|token)\b\s*[:=：]\s*[\"']?)"
    r"([A-Za-z0-9_\-./+=]{6,})"
)
_CN_PASSWORD = re.compile(r"(密码\s*[:：]\s*)(\S+)")
_BEARER = re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9_\-.]{12,})")
_SK_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")
_AWS_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_GITHUB_TOKEN = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
)


def redact_text(text: str) -> tuple[str, int]:
    """Return (redacted_text, number_of_redactions)."""
    if not text:
        return text, 0
    hits = 0

    def sub(pattern: re.Pattern[str], replacement, s: str) -> str:
        nonlocal hits
        new, n = pattern.subn(replacement, s)
        hits += n
        return new

    out = sub(_PRIVATE_KEY, "[REDACTED PRIVATE KEY]", text)
    out = sub(_SK_TOKEN, "[REDACTED]", out)
    out = sub(_AWS_KEY, "[REDACTED]", out)
    out = sub(_GITHUB_TOKEN, "[REDACTED]", out)
    out = sub(_BEARER, r"\1[REDACTED]", out)
    out = sub(_KEY_VALUE, r"\1[REDACTED]", out)
    out = sub(_CN_PASSWORD, r"\1[REDACTED]", out)
    return out, hits


def contains_secret(text: str) -> bool:
    _, hits = redact_text(text)
    return hits > 0
