from datetime import UTC, datetime, timedelta

import httpx
import pytest
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import BaseModel, ValidationError
from sqlalchemy.exc import OperationalError

from rescueai.db.enums import AttemptStatus, JobStatus, RecoveryActionType
from rescueai.jobs.errors import (
    ExecutionTimeoutError,
    InvalidJobInputError,
    RateLimitedError,
    UpstreamTimeoutError,
)
from rescueai.recovery.backoff import BackoffPolicy
from rescueai.recovery.classifier import Classification, classify
from rescueai.recovery.policy import HARD_MAX_ATTEMPTS, decide_after_failure, manual_retry_budget

NOW = datetime(2026, 12, 1, tzinfo=UTC)
POLICY = BackoffPolicy(base_seconds=2, max_seconds=60)
TRANSIENT = Classification(AttemptStatus.FAILED, True, "UpstreamTimeoutError", "declared")
PERMANENT = Classification(AttemptStatus.FAILED, False, "InvalidJobInputError", "declared")


# ------------------------------------------------------------------ backoff
@pytest.mark.parametrize(
    ("attempt", "ceiling"), [(1, 2), (2, 4), (3, 8), (5, 32), (6, 60), (50, 60)]
)
def test_exponential_ceiling_is_capped(attempt: int, ceiling: float) -> None:
    assert POLICY.ceiling(attempt) == ceiling


def test_equal_jitter_stays_between_half_and_full_ceiling() -> None:
    assert POLICY.delay(3, rng=lambda a, b: a) == 4  # minimum: half of 8
    assert POLICY.delay(3, rng=lambda a, b: b) == 8  # maximum: full 8
    for _ in range(200):
        assert 4 <= POLICY.delay(3) <= 8


def test_retry_after_is_honoured_but_capped() -> None:
    assert POLICY.delay(1, retry_after_seconds=30, rng=lambda a, b: a) == 30
    assert POLICY.delay(1, retry_after_seconds=10_000, rng=lambda a, b: a) == 60


# ------------------------------------------------------------------ classifier
class _Model(BaseModel):
    x: int


def _validation_error() -> ValidationError:
    try:
        _Model.model_validate({"x": "nope"})
    except ValidationError as exc:
        return exc
    raise AssertionError


@pytest.mark.parametrize(
    ("exc", "retryable", "status"),
    [
        (UpstreamTimeoutError("t"), True, AttemptStatus.FAILED),
        (RateLimitedError("r", retry_after_seconds=5), True, AttemptStatus.FAILED),
        (InvalidJobInputError("bad"), False, AttemptStatus.FAILED),
        (TimeoutError(), True, AttemptStatus.FAILED),
        (ConnectionResetError(), True, AttemptStatus.FAILED),
        (httpx.ReadTimeout("slow"), True, AttemptStatus.FAILED),
        (OperationalError("SELECT 1", {}, Exception("db down")), True, AttemptStatus.FAILED),
        (SoftTimeLimitExceeded(), True, AttemptStatus.TIMED_OUT),
        (ExecutionTimeoutError("deadline"), True, AttemptStatus.TIMED_OUT),
        (ValueError("bad value"), False, AttemptStatus.FAILED),
        (KeyError("missing"), False, AttemptStatus.FAILED),
        (_validation_error(), False, AttemptStatus.FAILED),
    ],
)
def test_classification(exc: BaseException, retryable: bool, status: AttemptStatus) -> None:
    result = classify(exc)
    assert result.retryable is retryable
    assert result.attempt_status == status
    assert result.error_type == type(exc).__name__


def test_unknown_exceptions_are_not_retried_indiscriminately() -> None:
    class SurpriseBug(Exception):
        pass

    result = classify(SurpriseBug("boom"))
    assert result.retryable is False
    assert "unrecognised" in result.reason


def test_retry_after_is_carried_through() -> None:
    assert classify(RateLimitedError("r", retry_after_seconds=7)).retry_after_seconds == 7


# ------------------------------------------------------------------ policy
def decide(cls: Classification = TRANSIENT, **overrides: object) -> object:
    kwargs: dict[str, object] = {
        "classification": cls,
        "attempt_count": 1,
        "max_attempts": 3,
        "cancel_requested": False,
        "now": NOW,
        "backoff": POLICY,
        "rng": lambda a, b: a,
    }
    kwargs.update(overrides)
    return decide_after_failure(**kwargs)  # type: ignore[arg-type]


def test_transient_failure_schedules_retry_with_backoff() -> None:
    d = decide(attempt_count=2)
    assert d.to_status == JobStatus.RETRY_SCHEDULED  # type: ignore[attr-defined]
    assert d.action_type == RecoveryActionType.RETRY_SCHEDULED  # type: ignore[attr-defined]
    assert d.next_retry_at == NOW + timedelta(seconds=2)  # type: ignore[attr-defined]


def test_permanent_failure_is_never_retried() -> None:
    d = decide(PERMANENT, attempt_count=1, max_attempts=10)
    assert d.to_status == JobStatus.FAILED  # type: ignore[attr-defined]
    assert d.next_retry_at is None  # type: ignore[attr-defined]


def test_exhausted_budget_dead_letters() -> None:
    d = decide(attempt_count=3, max_attempts=3)
    assert d.to_status == JobStatus.DEAD_LETTER  # type: ignore[attr-defined]
    assert d.action_type == RecoveryActionType.DEAD_LETTERED  # type: ignore[attr-defined]


def test_cancellation_wins_over_retry() -> None:
    assert decide(cancel_requested=True).to_status == JobStatus.CANCELLED  # type: ignore[attr-defined]


def test_interrupted_attempts_use_their_own_action_type() -> None:
    d = decide(interrupted=True)
    assert d.action_type == RecoveryActionType.INTERRUPTED_RECOVERED  # type: ignore[attr-defined]


def test_manual_retry_budget_respects_hard_ceiling() -> None:
    assert manual_retry_budget(attempt_count=3, extra_attempts=3) == 6
    assert manual_retry_budget(attempt_count=9, extra_attempts=3) == HARD_MAX_ATTEMPTS
    assert manual_retry_budget(attempt_count=10, extra_attempts=3) is None
