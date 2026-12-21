"""Dispatcher use-cases: the bridge from durable state (PostgreSQL) to the broker (Redis).

* ``relay_outbox``         publishes committed outbox rows to Celery (transactional outbox).
* ``promote_due_retries``  turns RETRY_SCHEDULED jobs whose time has come back into PENDING
                           (+ an outbox row). Retries are scheduled IN THE DATABASE, not as
                           Celery countdown tasks, so a Redis flush or restart cannot lose them.
* ``sweep_stale_running``  recovers jobs whose worker died (no heartbeat): the attempt becomes
                           INTERRUPTED and the recovery policy decides retry vs dead-letter.
* ``sweep_stale_queued``   re-dispatches QUEUED jobs whose broker message was lost.

All scans use ``FOR UPDATE SKIP LOCKED``, so running several dispatchers is safe.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy.orm import Session, sessionmaker

from rescueai.core.config import Settings
from rescueai.core.logging import get_logger
from rescueai.core.sanitize import sanitize_text
from rescueai.db.enums import ActorType, AttemptStatus, JobStatus, RecoveryActionType
from rescueai.db.models import OutboxEvent, RecoveryAction
from rescueai.recovery.classifier import Classification
from rescueai.recovery.state_machine import assert_transition
from rescueai.repositories.attempts import AttemptRepository
from rescueai.repositories.jobs import JobRepository
from rescueai.repositories.outbox import EXECUTE_REQUESTED, OutboxRepository
from rescueai.repositories.recovery import RecoveryActionRepository
from rescueai.services.execution import Clock, record_failure, utcnow

logger = get_logger(__name__)


class Publisher(Protocol):
    def publish(self, event: OutboxEvent) -> None:
        """Hand the event to the broker. Raise on failure."""


@dataclass(frozen=True)
class RelayResult:
    published: int
    failed: int


def relay_outbox(
    session_factory: sessionmaker[Session],
    publisher: Publisher,
    *,
    batch_size: int,
    clock: Clock = utcnow,
) -> RelayResult:
    """Publish unpublished outbox rows, oldest first.

    Publish-then-commit: if we crash after publishing but before committing ``published_at``,
    the row is published AGAIN on the next run. That duplicate is harmless because consumers are
    idempotent (attempt fencing in the executor, ``request_id`` for analyses). The opposite order
    (commit, then publish) could lose messages, which is worse.

    On the first publish failure the batch stops: when the broker is down every publish would
    fail, and each one could block for the connection timeout.
    """
    published = failed = 0
    with session_factory() as session, session.begin():
        jobs = JobRepository(session)
        for event in OutboxRepository(session).claim_unpublished(limit=batch_size):
            event.publish_attempts += 1
            try:
                publisher.publish(event)
            except Exception as exc:
                event.last_error = sanitize_text(f"{type(exc).__name__}: {exc}", max_length=500)
                failed += 1
                logger.warning(
                    "outbox_publish_failed",
                    event_id=str(event.id),
                    event_type=event.event_type,
                    error_type=type(exc).__name__,
                    publish_attempts=event.publish_attempts,
                )
                break
            event.published_at = clock()
            event.last_error = None
            published += 1
            if event.event_type == EXECUTE_REQUESTED:
                jobs.mark_queued_if_pending(event.aggregate_id)
    if published or failed:
        logger.info("outbox_relayed", published=published, failed=failed)
    return RelayResult(published, failed)


def promote_due_retries(
    session_factory: sessionmaker[Session], *, limit: int, clock: Clock = utcnow
) -> int:
    with session_factory() as session, session.begin():
        jobs = JobRepository(session).due_retries(clock(), limit=limit)
        outbox = OutboxRepository(session)
        for job in jobs:
            assert_transition(job.status, JobStatus.PENDING)
            job.status = JobStatus.PENDING
            job.next_retry_at = None
            job.version += 1
            outbox.add_execute_requested(job.id, job.attempt_count + 1)
    if jobs:
        logger.info("retries_promoted", count=len(jobs))
    return len(jobs)


def sweep_stale_running(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    limit: int = 100,
    clock: Clock = utcnow,
    rng: Callable[[float, float], float] | None = None,
) -> int:
    """Recover RUNNING jobs whose heartbeat expired (worker crash, OOM kill, hard time limit,
    host loss). The running attempt is closed as INTERRUPTED and counted against the budget, so
    a job that crashes its worker every time still ends in DEAD_LETTER instead of looping."""
    now = clock()
    cutoff = now - timedelta(seconds=settings.stale_running_after_seconds)
    recovered = 0
    with session_factory() as session, session.begin():
        attempts = AttemptRepository(session)
        for job in JobRepository(session).stale_running(cutoff, limit=limit):
            attempt = attempts.running_for_job(job.id)
            if attempt is None:  # defensive; the schema makes this nearly impossible
                logger.error("running_job_without_attempt", job_id=str(job.id))
                continue
            silent_since = job.heartbeat_at or job.locked_at or attempt.started_at
            record_failure(
                session,
                job=job,
                attempt=attempt,
                classification=Classification(
                    AttemptStatus.INTERRUPTED,
                    retryable=True,
                    error_type="WorkerLost",
                    reason="no heartbeat; worker presumed dead",
                ),
                error_message=(
                    f"No heartbeat since {silent_since.isoformat()}; the worker is presumed dead "
                    "(crash, OOM kill, hard time limit or host loss)."
                ),
                stack_trace=None,
                finished_at=max(now, attempt.started_at),
                duration_ms=int(
                    (max(now, attempt.started_at) - attempt.started_at).total_seconds() * 1000
                ),
                settings=settings,
                rng=rng,
                interrupted=True,
            )
            recovered += 1
            logger.warning("stale_running_job_recovered", job_id=str(job.id), to_status=job.status)
    return recovered


def sweep_stale_queued(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    limit: int = 100,
    clock: Clock = utcnow,
) -> int:
    """QUEUED for too long means the broker message is probably gone (Redis flushed, message
    purged, publisher bug). Send the job back through the outbox. If the original message turns up
    after all, attempt fencing makes one of the two deliveries a no-op."""
    now = clock()
    cutoff = now - timedelta(seconds=settings.stale_queued_after_seconds)
    with session_factory() as session, session.begin():
        jobs = JobRepository(session).stale_queued(cutoff, limit=limit)
        outbox = OutboxRepository(session)
        actions = RecoveryActionRepository(session)
        for job in jobs:
            assert_transition(job.status, JobStatus.PENDING)
            job.status = JobStatus.PENDING
            job.version += 1
            outbox.add_execute_requested(job.id, job.attempt_count + 1)
            actions.add(
                RecoveryAction(
                    job_id=job.id,
                    action_type=RecoveryActionType.REDISPATCHED,
                    actor_type=ActorType.SYSTEM,
                    from_status=JobStatus.QUEUED,
                    to_status=JobStatus.PENDING,
                    reason=f"not picked up within {settings.stale_queued_after_seconds}s; "
                    "broker message presumed lost",
                )
            )
            logger.warning("stale_queued_job_redispatched", job_id=str(job.id))
    return len(jobs)


def last_sweep_due(last: datetime | None, now: datetime, interval_seconds: float) -> bool:
    return last is None or (now - last).total_seconds() >= interval_seconds
