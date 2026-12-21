"""Text sanitization for anything that leaves its original context: error messages and stack
traces stored in PostgreSQL, shown through the API, or sent to the AI service.

Key-based redaction in the logger (``core.logging``) cannot see secrets embedded in free text.
This module masks the common shapes of credentials and personal data inside text. It is a
best-effort defence in depth, not a guarantee: the primary rule is still that job payloads must
never carry secrets.
"""

import re

REDACTED = "[REDACTED]"

# (pattern, replacement). Order matters: specific shapes before generic ones.
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # PEM private keys.
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        "[REDACTED PRIVATE KEY]",
    ),
    # Credentials embedded in URLs: scheme://user:password@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^\s/@:]+:[^\s/@]+@"), r"\1" + REDACTED + "@"),
    # Authorization headers / bearer tokens.
    (re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=\-]{8,}"), r"\1 " + REDACTED),
    # JSON Web Tokens.
    (
        re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\b"),
        REDACTED,
    ),
    # Provider-style API keys (OpenAI, Stripe, GitHub, Slack, AWS access key ids).
    (
        re.compile(
            r"\b(?:sk|pk|rk)[-_](?:live[-_]|test[-_]|proj[-_])?[A-Za-z0-9_\-]{16,}\b"
            r"|\bgh[pousr]_[A-Za-z0-9]{20,}\b"
            r"|\bxox[abposr]-[A-Za-z0-9\-]{10,}\b"
            r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
        ),
        REDACTED,
    ),
    # key=value / key: value pairs whose key looks sensitive.
    (
        re.compile(
            r"(?i)\b([A-Za-z0-9_\-]*(?:password|passwd|pwd|secret|api[_\-]?key|access[_\-]?key|"
            r"token|auth|credential|session)[A-Za-z0-9_\-]*)"
            r"([\"']?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;&\"']+)"
        ),
        r"\1\2" + REDACTED,
    ),
    # E-mail addresses (personal data).
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[EMAIL]"),
    # Payment-card-like digit runs (13-19 digits, optional separators).
    (re.compile(r"\b(?:\d[ \-]?){12,18}\d\b"), "[NUMBER]"),
    # Long hex / base64 blobs that are probably secrets or tokens.
    (re.compile(r"\b[A-Fa-f0-9]{40,}\b"), REDACTED),
]

# C0 control characters except tab and newline: they can corrupt logs or terminals.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def sanitize_text(text: str | None, *, max_length: int | None = None) -> str | None:
    """Mask secrets and personal data in ``text`` and bound its length (keeping the start)."""
    if text is None:
        return None
    cleaned = _CONTROL_CHARS.sub("", text)
    for pattern, replacement in _PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    if max_length is not None and len(cleaned) > max_length:
        marker = "...[truncated]"
        cleaned = cleaned[: max(0, max_length - len(marker))] + marker
    return cleaned


def sanitize_trace(trace: str | None, *, max_length: int) -> str | None:
    """Like ``sanitize_text`` but keeps the END of a stack trace (where the error is)."""
    if trace is None:
        return None
    cleaned = sanitize_text(trace) or ""
    if len(cleaned) > max_length:
        marker = "[truncated]...\n"
        cleaned = marker + cleaned[-(max_length - len(marker)) :]
    return cleaned
