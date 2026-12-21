"""Worker-side use-cases: claim a job, run its handler, record the outcome.

Delivery is AT-LEAST-ONCE (Celery ``acks_late`` + Redis redelivery + outbox re-publication), so
this module assumes every message may arrive twice, late, or after the job has moved on. Three
guards keep a duplicate from producing a second execution:

1. **Claim under a row lock.** ``SELECT ... FOR UPDATE`` on the job, then a state check: only a
   PENDING/QUEUED job can be claimed. A second delivery finds RUNNING (or a final state) and is
   dropped.
2. **Attempt fencing.** Each message carries ``expected_attempt``; a stale message from an earlier
   cycle (e.g. a redelivery that arrives after a retry was scheduled) does not match and is
   dropped.
3. **Database uniqueness.** ``uq_job_attempts_one_running_per_job`` makes two RUNNING attempts for
   one job impossible even if the code above had a bug.

None of this is "exactly-once": a worker can still crash AFTER a side effect and BEFORE the
commit, and the sweeper will run the job again. That is why handlers are written to be
idempotent (see ``jobs/handlers/etl.py``) and pass idempotency keys to external systems.
"""

import random
import threading
import time
import traceback
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from rescueai.core.config import Settings
from rescueai.core.logging import get_logger
from rescueai.core.sanitize import sanitize_text, sanitize_trace
from rescueai.db.enums import ActorType, AttemptStatus, JobStatus, JobType, RecoveryActionType
from rescueai.db.models import Job, JobAttempt, RecoveryAction
from rescueai.jobs.context import JobContext
from rescueai.jobs.errors import JobCancelledError
from rescueai.jobs.handlers import HANDLERS, Handler
from rescueai.recovery.backoff import BackoffPolicy
from rescueai.recovery.classifier import Classification, classify
from rescueai.recovery.policy import decide_after_failure
from rescueai.recovery.state_machine import CLAIMABLE_STATUSES, assert_transition
from rescueai.repositories.analyses import AnalysisRepository
from rescueai.repositories.attempts import AttemptRepository
from rescueai.repositories.jobs import JobRepository
from rescueai.repositories.outbox import OutboxRepository
from rescueai.repositories.recovery import RecoveryActionRepository, ResultRepository

logger = get_logger(__name__)

ERROR_MESSAGE_MAX = 4000
STACK_TRACE_MAX = 20000
Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


class Outcome(StrEnum):
    SUCCEEDED = "succeeded"
    RETRY_SCHEDULED = "retry_scheduled"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"  # duplicate / stale message, or the job no longer exists
    LOST_OWNERSHIP = "lost_ownership"  # the sweeper took the job over while we ran it


_STATUS_OUTCOME = {
    JobStatus.SUCCEEDED: Outcome.SUCCEEDED,
    JobStatus.RETRY_SCHEDULED: Outcome.RETRY_SCHEDULED,
    JobStatus.FAILED: Outcome.FAILED,
    JobStatus.DEAD_LETTER: Outcome.DEAD_LETTER,
    JobStatus.CANCELLED: Outcome.CANCELLED,
}


@dataclass(frozen=True)
class ExecutionResult:
    outcome: Outcome
    detail: str = ""
    attempt_number: int | None = None


@dataclass(frozen=True)
class _Claim:
    attempt_id: uuid.UUID
    attempt_number: int
    job_type: JobType
    payload: dict[str, Any]
    correlation_id: str | None


def apply_final_failure_side_effects(
    session: Session, job: Job, settings: Settings, *, requested_by: str = "system"
) -> None:
    """Shared by the worker and the sweeper when a job lands in FAILED / DEAD_LETTER."""
    AnalysisRepository(session).record_outcome(job.id, recovered=False)
    if settings.ai_auto_analyze:
        OutboxRepository(session).add_analysis_requested(job.id, requested_by=requested_by)


def record_failure(
    session: Session,
    *,
    job: Job,
    attempt: JobAttempt,
    classification: Classification,
    error_message: str | None,
    stack_trace: str | None,
    finished_at: datetime,
    duration_ms: int,
    settings: Settings,
    rng: Callable[[float, float], float] | None = None,
    interrupted: bool = False,
) -> JobStatus:
    """Close a failed attempt and move the job per the recovery policy. Caller holds the lock."""
    attempt.status = classification.attempt_status
    attempt.error_type = classification.error_type[:200]
    attempt.error_message = sanitize_text(error_message, max_length=ERROR_MESSAGE_MAX)
    attempt.stack_trace = sanitize_trace(stack_trace, max_length=STACK_TRACE_MAX)
    attempt.retryable = classification.retryable
    attempt.finished_at = finished_at
    attempt.duration_ms = max(0, duration_ms)

    decision = decide_after_failure(
        classification=classification,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        cancel_requested=job.cancel_requested,
        now=finished_at,
        backoff=BackoffPolicy(settings.retry_base_delay_seconds, settings.retry_max_delay_seconds),
        rng=rng,
        interrupted=interrupted,
    )
    from_status = job.status
    assert_transition(from_status, decision.to_status)
    job.status = decision.to_status
    job.next_retry_at = decision.next_retry_at
    job.locked_by = job.locked_at = job.heartbeat_at = None
    job.version += 1
    if decision.to_status in (JobStatus.FAILED, JobStatus.DEAD_LETTER, JobStatus.CANCELLED):
        job.completed_at = max(finished_at, job.started_at or finished_at)

    RecoveryActionRepository(session).add(
        RecoveryAction(
            job_id=job.id,
            attempt_id=attempt.id,
            action_type=decision.action_type,
            actor_type=ActorType.SYSTEM,
            from_status=from_status,
            to_status=decision.to_status,
            reason=decision.reason,
            scheduled_for=decision.next_retry_at,
            details={
                "error_type": classification.error_type,
                "retryable": classification.retryable,
                "classification": classification.reason,
                "attempt_number": attempt.attempt_number,
            },
        )
    )
    if decision.to_status in (JobStatus.FAILED, JobStatus.DEAD_LETTER):
        apply_final_failure_side_effects(session, job, settings)
    return decision.to_status


class _Heartbeat:
    """Background thread renewing the job's lease while the handler runs.

    The heartbeat is what lets the sweeper tell "slow" from "dead": a job is only presumed
    abandoned once its heartbeat is older than STALE_RUNNING_AFTER_SECONDS. It also carries
    cancellation requests from the database to the running handler.
    """

    def __init__(
        self,
        *,
        job_id: uuid.UUID,
        worker_id: str,
        interval: float,
        session_factory: sessionmaker[Session],
        cancel_event: threading.Event,
        clock: Clock,
    ) -> None:
        self._job_id = job_id
        self._worker_id = worker_id
        self._interval = interval
        self._session_factory = session_factory
        self._cancel_event = cancel_event
        self._clock = clock
        self._stop = threading.Event()
        self.lost = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"heartbeat-{job_id}", daemon=True)

    def __enter__(self) -> "_Heartbeat":
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=self._interval + 5)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                with self._session_factory() as session, session.begin():
                    cancel = JobRepository(session).heartbeat(
                        self._job_id, self._worker_id, self._clock()
                    )
            except Exception as exc:  # a DB blip must not kill the attempt; next beat retries
                logger.warning(
                    "heartbeat_failed", job_id=str(self._job_id), error=type(exc).__name__
                )
                continue
            if cancel is None:
                self.lost.set()
                self._cancel_event.set()  # stop the handler at its next checkpoint
                return
            if cancel:
                self._cancel_event.set()


class JobExecutor:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        worker_id: str,
        handlers: dict[JobType, Handler] | None = None,
        clock: Clock = utcnow,
        rng: Callable[[float, float], float] = random.uniform,
        crash: Callable[[], None] | None = None,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.worker_id = worker_id
        self.handlers = handlers if handlers is not None else HANDLERS
        self.clock = clock
        self.rng = rng
        self.crash = crash

    # ------------------------------------------------------------------ claim
    def _claim(self, job_id: uuid.UUID, expected_attempt: int | None) -> _Claim | ExecutionResult:
        with self.session_factory() as session, session.begin():
            job = JobRepository(session).get_for_update(job_id)
            if job is None:
                return ExecutionResult(Outcome.SKIPPED, "job not found")
            if job.status not in CLAIMABLE_STATUSES:
                return ExecutionResult(Outcome.SKIPPED, f"job is {job.status}; message dropped")
            if expected_attempt is not None and job.attempt_count + 1 != expected_attempt:
                return ExecutionResult(
                    Outcome.SKIPPED,
                    f"stale message for attempt {expected_attempt}; next is "
                    f"{job.attempt_count + 1}",
                )
            if job.attempt_count >= job.max_attempts:  # defensive: never exceed the budget
                return ExecutionResult(Outcome.SKIPPED, "retry budget already exhausted")

            now = self.clock()
            assert_transition(job.status, JobStatus.RUNNING)
            job.status = JobStatus.RUNNING
            job.attempt_count += 1
            job.started_at = job.started_at or now
            job.locked_by = self.worker_id
            job.locked_at = job.heartbeat_at = now
            job.next_retry_at = None
            job.version += 1
            attempt = AttemptRepository(session).add(
                JobAttempt(
                    job_id=job.id,
                    attempt_number=job.attempt_count,
                    status=AttemptStatus.RUNNING,
                    worker_id=self.worker_id,
                    correlation_id=job.correlation_id,
                    started_at=now,
                )
            )
            return _Claim(
                attempt_id=attempt.id,
                attempt_number=attempt.attempt_number,
                job_type=job.job_type,
                payload=dict(job.payload),
                correlation_id=job.correlation_id,
            )

    # ------------------------------------------------------------------ run
    def execute(self, job_id: uuid.UUID, expected_attempt: int | None = None) -> ExecutionResult:
        claim = self._claim(job_id, expected_attempt)
        if isinstance(claim, ExecutionResult):
            logger.info("job_message_skipped", job_id=str(job_id), reason=claim.detail)
            return claim

        log = logger.bind(
            job_id=str(job_id),
            attempt_id=str(claim.attempt_id),
            attempt_number=claim.attempt_number,
            job_type=claim.job_type,
            correlation_id=claim.correlation_id,
        )
        log.info("attempt_started")
        cancel_event = threading.Event()
        ctx = JobContext(
            job_id=job_id,
            attempt_id=claim.attempt_id,
            attempt_number=claim.attempt_number,
            payload=claim.payload,
            settings=self.settings,
            session_factory=self.session_factory,
            deadline=time.monotonic() + self.settings.task_soft_time_limit_seconds,
            cancel_event=cancel_event,
        )
        if self.crash is not None:
            ctx.crash = self.crash

        started = time.perf_counter()
        result: dict[str, Any] | None = None
        error: BaseException | None = None
        heartbeat = _Heartbeat(
            job_id=job_id,
            worker_id=self.worker_id,
            interval=self.settings.heartbeat_interval_seconds,
            session_factory=self.session_factory,
            cancel_event=cancel_event,
            clock=self.clock,
        )
        with heartbeat:
            try:
                result = self.handlers[claim.job_type](ctx)
            except Exception as exc:  # classified below; BaseException (crash) propagates
                error = exc
        duration_ms = int((time.perf_counter() - started) * 1000)

        outcome = self._finish(job_id, claim, result, error, duration_ms)
        log.info(
            "attempt_finished",
            outcome=outcome.outcome,
            duration_ms=duration_ms,
            error_type=type(error).__name__ if error else None,
        )
        return outcome

    # ------------------------------------------------------------------ finish
    def _finish(
        self,
        job_id: uuid.UUID,
        claim: _Claim,
        result: dict[str, Any] | None,
        error: BaseException | None,
        duration_ms: int,
    ) -> ExecutionResult:
        with self.session_factory() as session, session.begin():
            job = JobRepository(session).get_for_update(job_id)
            attempt = AttemptRepository(session).get_for_update(claim.attempt_id)
            if (
                job is None
                or attempt is None
                or attempt.status != AttemptStatus.RUNNING
                or job.status != JobStatus.RUNNING
                or job.locked_by != self.worker_id
            ):
                # The sweeper declared us dead (missed heartbeats) and already recovered the
                # job. Our outcome is discarded; the side effects (if any) were idempotent.
                logger.warning("attempt_ownership_lost", job_id=str(job_id))
                return ExecutionResult(Outcome.LOST_OWNERSHIP, attempt_number=claim.attempt_number)

            finished_at = max(self.clock(), attempt.started_at)
            if error is None:
                return self._succeed(session, job, attempt, result or {}, finished_at, duration_ms)
            if isinstance(error, JobCancelledError):
                return self._cancel(session, job, attempt, finished_at, duration_ms)

            classification = classify(error)
            trace = "".join(traceback.format_exception(error))
            status = record_failure(
                session,
                job=job,
                attempt=attempt,
                classification=classification,
                error_message=str(error) or classification.error_type,
                stack_trace=trace,
                finished_at=finished_at,
                duration_ms=duration_ms,
                settings=self.settings,
                rng=self.rng,
            )
            return ExecutionResult(
                _STATUS_OUTCOME[status], classification.reason, claim.attempt_number
            )

    def _succeed(
        self,
        session: Session,
        job: Job,
        attempt: JobAttempt,
        result: dict[str, Any],
        finished_at: datetime,
        duration_ms: int,
    ) -> ExecutionResult:
        attempt.status = AttemptStatus.SUCCEEDED
        attempt.finished_at = finished_at
        attempt.duration_ms = duration_ms
        # Same transaction as the status change: the result exists iff the job SUCCEEDED.
        ResultRepository(session).insert_if_absent(job.id, attempt.id, result)
        assert_transition(job.status, JobStatus.SUCCEEDED)
        job.status = JobStatus.SUCCEEDED
        job.completed_at = finished_at
        job.locked_by = job.locked_at = job.heartbeat_at = None
        job.version += 1
        AnalysisRepository(session).record_outcome(job.id, recovered=True)
        return ExecutionResult(Outcome.SUCCEEDED, attempt_number=attempt.attempt_number)

    def _cancel(
        self,
        session: Session,
        job: Job,
        attempt: JobAttempt,
        finished_at: datetime,
        duration_ms: int,
    ) -> ExecutionResult:
        attempt.status = AttemptStatus.INTERRUPTED
        attempt.error_type = "JobCancelled"
        attempt.error_message = "Stopped at a checkpoint because cancellation was requested."
        attempt.retryable = False
        attempt.finished_at = finished_at
        attempt.duration_ms = duration_ms
        assert_transition(job.status, JobStatus.CANCELLED)
        job.status = JobStatus.CANCELLED
        job.completed_at = finished_at
        job.locked_by = job.locked_at = job.heartbeat_at = None
        job.version += 1
        RecoveryActionRepository(session).add(
            RecoveryAction(
                job_id=job.id,
                attempt_id=attempt.id,
                action_type=RecoveryActionType.CANCELLED,
                actor_type=ActorType.SYSTEM,
                from_status=JobStatus.RUNNING,
                to_status=JobStatus.CANCELLED,
                reason="cancellation honoured at a handler checkpoint",
            )
        )
        return ExecutionResult(Outcome.CANCELLED, attempt_number=attempt.attempt_number)
