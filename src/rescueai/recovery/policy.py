"""The deterministic recovery policy: given a failed attempt, what happens to the job next?

This is pure (no I/O, injectable clock and randomness), so every rule is unit-testable. The AI
analysis never feeds into it: an LLM can be wrong, slow or unavailable, and retry safety must not
depend on it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from rescueai.db.enums import JobStatus, RecoveryActionType
from rescueai.recovery.backoff import BackoffPolicy
from rescueai.recovery.classifier import Classification

# Absolute ceiling on attempts per job, mirrored by the jobs.max_attempts CHECK constraint.
HARD_MAX_ATTEMPTS = 10


@dataclass(frozen=True)
class FailureDecision:
    to_status: JobStatus
    action_type: RecoveryActionType
    reason: str
    next_retry_at: datetime | None = None


def decide_after_failure(
    *,
    classification: Classification,
    attempt_count: int,
    max_attempts: int,
    cancel_requested: bool,
    now: datetime,
    backoff: BackoffPolicy,
    rng: Callable[[float, float], float] | None = None,
    interrupted: bool = False,
) -> FailureDecision:
    """Decide the next state after attempt number ``attempt_count`` failed.

    Order: a pending cancellation wins; then non-retryable errors stop immediately; then the
    retry budget; only then is a retry scheduled.
    """
    if cancel_requested:
        return FailureDecision(
            JobStatus.CANCELLED, RecoveryActionType.CANCELLED, "cancellation was requested"
        )
    if not classification.retryable:
        return FailureDecision(
            JobStatus.FAILED,
            RecoveryActionType.MARKED_FAILED,
            f"non-retryable {classification.error_type}: {classification.reason}",
        )
    if attempt_count >= max_attempts:
        return FailureDecision(
            JobStatus.DEAD_LETTER,
            RecoveryActionType.DEAD_LETTERED,
            f"retry budget exhausted ({attempt_count}/{max_attempts} attempts)",
        )
    kwargs = {"rng": rng} if rng is not None else {}
    delay = backoff.delay(
        attempt_count, retry_after_seconds=classification.retry_after_seconds, **kwargs
    )
    action = (
        RecoveryActionType.INTERRUPTED_RECOVERED
        if interrupted
        else RecoveryActionType.RETRY_SCHEDULED
    )
    return FailureDecision(
        JobStatus.RETRY_SCHEDULED,
        action,
        f"retryable {classification.error_type}; retry {attempt_count + 1}/{max_attempts} "
        f"in {delay:.1f}s",
        next_retry_at=now + timedelta(seconds=delay),
    )


def manual_retry_budget(*, attempt_count: int, extra_attempts: int) -> int | None:
    """New ``max_attempts`` for a manual retry, or ``None`` if the hard ceiling is reached."""
    if attempt_count >= HARD_MAX_ATTEMPTS:
        return None
    return min(HARD_MAX_ATTEMPTS, attempt_count + extra_attempts)
