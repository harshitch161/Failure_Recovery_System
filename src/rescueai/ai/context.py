"""Builds the (sanitized, bounded) context the model sees about a failed job.

What is sent: job type and status, retry budget, per-attempt status / error type / sanitized
error message, the tail of the latest sanitized stack trace, and recovery decisions.
What is NEVER sent: payload VALUES (only field names plus a few non-sensitive enum-like fields
and the URL host), idempotency keys, worker ids, correlation ids, or anything secret.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from rescueai.core.sanitize import sanitize_text, sanitize_trace
from rescueai.db.enums import AttemptStatus
from rescueai.db.models import Job, JobAttempt, RecoveryAction

# Payload fields whose values are safe and useful for diagnosis.
_SAFE_PAYLOAD_FIELDS = {
    "method", "timeout_seconds", "batch_size", "report_type", "period_days", "output_format",
}  # fmt: skip
_FAILED_STATUSES = {AttemptStatus.FAILED, AttemptStatus.TIMED_OUT, AttemptStatus.INTERRUPTED}


@dataclass(frozen=True)
class AnalysisContext:
    text: str  # JSON document for the prompt
    last_attempt_id: uuid.UUID | None  # plain values, not ORM objects: usable after the session
    last_error_retryable: bool | None


def _payload_view(payload: dict[str, Any]) -> dict[str, Any]:
    view: dict[str, Any] = {"fields": sorted(payload)}
    for key in _SAFE_PAYLOAD_FIELDS & payload.keys():
        view[key] = payload[key]
    if isinstance(payload.get("url"), str):
        view["url_host"] = urlsplit(payload["url"]).hostname
    if isinstance(payload.get("simulate"), dict):
        view["simulated_outcome"] = payload["simulate"].get("outcome")
    return view


def failed_attempts(attempts: list[JobAttempt]) -> list[JobAttempt]:
    return [a for a in attempts if a.status in _FAILED_STATUSES]


def build_context(
    job: Job,
    attempts: list[JobAttempt],
    actions: list[RecoveryAction],
    *,
    max_chars: int,
) -> AnalysisContext:
    failures = failed_attempts(attempts)
    last = failures[-1] if failures else None

    def render(trace_chars: int, message_chars: int, max_attempts_shown: int) -> str:
        shown = attempts[-max_attempts_shown:]
        document = {
            "job": {
                "job_type": job.job_type,
                "status": job.status,
                "attempt_count": job.attempt_count,
                "max_attempts": job.max_attempts,
                "cancel_requested": job.cancel_requested,
                "payload": _payload_view(job.payload),
            },
            "attempts_omitted": len(attempts) - len(shown),
            "attempts": [
                {
                    "attempt_number": a.attempt_number,
                    "status": a.status,
                    "error_type": a.error_type,
                    "error_message": sanitize_text(a.error_message, max_length=message_chars),
                    "retryable": a.retryable,
                    "duration_ms": a.duration_ms,
                }
                for a in shown
            ],
            "latest_stack_trace_tail": (
                sanitize_trace(last.stack_trace, max_length=trace_chars)
                if last is not None and last.stack_trace and trace_chars > 0
                else None
            ),
            "recovery_decisions": [
                {
                    "action": r.action_type,
                    "from": r.from_status,
                    "to": r.to_status,
                    "reason": sanitize_text(r.reason, max_length=200),
                }
                for r in actions[-10:]
            ],
        }
        return json.dumps(document, default=str, ensure_ascii=False)

    # Shrink progressively until the context fits the budget (traces go first).
    for trace_chars, message_chars, shown in (
        (3000, 800, 10), (1500, 500, 10), (500, 300, 5), (0, 200, 3), (0, 120, 1),
    ):  # fmt: skip
        text = render(trace_chars, message_chars, shown)
        if len(text) <= max_chars:
            break
    else:
        text = text[:max_chars]
    return AnalysisContext(
        text=text,
        last_attempt_id=last.id if last is not None else None,
        last_error_retryable=last.retryable if last is not None else None,
    )
