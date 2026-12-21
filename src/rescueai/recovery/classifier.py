"""Deterministic failure classification: exception -> (attempt status, retryable, error type).

Rules, in order:
1. A soft time limit -> TIMED_OUT, retryable (the job may be fine; the host may have been slow).
2. Our own ``JobError`` hierarchy -> its declared ``retryable``.
3. A short allow-list of known-transient library errors (timeouts, connection failures,
   dropped database connections) -> retryable.
4. EVERYTHING ELSE -> not retryable. An unknown exception is most likely a bug or bad input;
   retrying it indiscriminately only burns the budget and hides the problem. The job goes to
   FAILED, gets an analysis, and a human decides.
"""

import socket
from dataclasses import dataclass

import httpx
from celery.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError
from sqlalchemy.exc import DisconnectionError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyPoolTimeout

from rescueai.db.enums import AttemptStatus
from rescueai.jobs.errors import ExecutionTimeoutError, JobError, RateLimitedError

_TRANSIENT_TYPES: tuple[type[BaseException], ...] = (
    TimeoutError,
    socket.timeout,
    ConnectionError,  # includes ConnectionRefusedError / ConnectionResetError
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
    OperationalError,
    DisconnectionError,
    SQLAlchemyPoolTimeout,
)

_PERMANENT_TYPES: tuple[type[BaseException], ...] = (
    ValidationError,
    ValueError,
    TypeError,
    KeyError,
    LookupError,
    PermissionError,
    NotImplementedError,
)


@dataclass(frozen=True)
class Classification:
    attempt_status: AttemptStatus
    retryable: bool
    error_type: str
    reason: str
    retry_after_seconds: float | None = None


def classify(exc: BaseException) -> Classification:
    error_type = type(exc).__name__
    if isinstance(exc, SoftTimeLimitExceeded | ExecutionTimeoutError):
        return Classification(AttemptStatus.TIMED_OUT, True, error_type, "execution time limit")
    if isinstance(exc, JobError):
        retry_after = exc.retry_after_seconds if isinstance(exc, RateLimitedError) else None
        reason = "declared transient" if exc.retryable else "declared permanent"
        return Classification(AttemptStatus.FAILED, exc.retryable, error_type, reason, retry_after)
    if isinstance(exc, _TRANSIENT_TYPES):
        return Classification(AttemptStatus.FAILED, True, error_type, "known transient error")
    if isinstance(exc, _PERMANENT_TYPES):
        return Classification(AttemptStatus.FAILED, False, error_type, "known permanent error")
    return Classification(
        AttemptStatus.FAILED, False, error_type, "unrecognised error; not retried automatically"
    )
