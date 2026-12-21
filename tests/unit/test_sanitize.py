import pytest

from rescueai.core.sanitize import REDACTED, sanitize_text, sanitize_trace


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        ("connect postgresql://admin:hunter2@db:5432/x failed", "hunter2"),
        ("Authorization: Bearer abcdefghijklmnop123", "abcdefghijklmnop123"),
        ("key sk-proj-ABCDEFGHIJKLMNOPQRSTUV123 rejected", "sk-proj-ABCDEFGHIJKLMNOPQRSTUV123"),
        ("password=s3cr3t&user=bob", "s3cr3t"),
        ('{"api_key": "xyz-123-very-secret"}', "xyz-123-very-secret"),
        ("token: ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abcdefghijklmnopqrstuvwxyz0123"),
        ("jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJlLXZhbHVl", "eyJzdWIiOiIxIn0"),
        ("user jane.doe@example.com not found", "jane.doe@example.com"),
        ("card 4111 1111 1111 1111 declined", "4111 1111 1111 1111"),
        ("AKIAABCDEFGHIJKLMNOP leaked", "AKIAABCDEFGHIJKLMNOP"),
    ],
)
def test_secrets_are_masked(raw: str, secret: str) -> None:
    cleaned = sanitize_text(raw)
    assert cleaned is not None
    assert secret not in cleaned


def test_plain_errors_survive() -> None:
    text = "UpstreamTimeoutError: inventory-api did not respond within 5s (attempt 2)"
    assert sanitize_text(text) == text


def test_uuids_are_kept_for_debugging() -> None:
    text = "job 0b9f1c4e-8a52-4d4e-9c1b-6b3b5d2f7a10 failed"
    assert sanitize_text(text) == text


def test_control_characters_are_removed() -> None:
    assert sanitize_text("a\x00b\x1b[31mc\nd") == "ab[31mc\nd"


def test_length_bound_keeps_start() -> None:
    cleaned = sanitize_text("x" * 100, max_length=30)
    assert cleaned is not None
    assert len(cleaned) == 30
    assert cleaned.endswith("[truncated]")


def test_trace_bound_keeps_the_end() -> None:
    trace = "frame\n" * 1000 + "ValueError: the real problem"
    cleaned = sanitize_trace(trace, max_length=200)
    assert cleaned is not None
    assert len(cleaned) == 200
    assert cleaned.endswith("ValueError: the real problem")


def test_none_passes_through() -> None:
    assert sanitize_text(None) is None
    assert sanitize_trace(None, max_length=10) is None
    assert REDACTED == "[REDACTED]"
