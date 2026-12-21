"""Job use-cases. This layer owns the transaction boundary: one public function = one unit of
work, committed or rolled back as a whole. Repositories never commit."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from rescueai.ai.context import failed_attempts
from rescueai.core.errors import (
    AnalysisNotFoundError,
    IdempotencyConflictError,
    InvalidStateError,
    JobNotFoundError,
    NotFoundError,
    StaleStateError,
)
from rescueai.db.enums import ActorType, FeedbackRating, JobStatus, RecoveryActionType
from rescueai.db.models import FailureAnalysis, Job, JobAttempt, JobResult, RecoveryAction
from rescueai.recovery.policy import HARD_MAX_ATTEMPTS, manual_retry_budget
from rescueai.recovery.state_machine import (
    CANCELLABLE_NOW,
    MANUALLY_RETRYABLE,
    assert_transition,
)
from rescueai.repositories.analyses import AnalysisRepository
from rescueai.repositories.attempts import AttemptRepository
from rescueai.repositories.audit import AuditRepository
from rescueai.repositories.jobs import JobFilters, JobRepository
from rescueai.repositories.outbox import ANALYSIS_REQUESTED, OutboxRepository
from rescueai.repositories.recovery import RecoveryActionRepository, ResultRepository
from rescueai.schemas.job import JobCreateModel, request_fingerprint

# Normally one pass. A second pass is only needed if the row that blocked our INSERT vanished
# before we could read it (e.g. its transaction rolled back): then we simply try again.
_MAX_INSERT_PASSES = 3


@dataclass(frozen=True)
class CreateJobResult:
    job: Job
    created: bool  # False => an idempotent replay of an earlier identical request


def create_job(
    session: Session,
    request: JobCreateModel,
    *,
    correlation_id: str | None,
    default_max_attempts: int,
) -> CreateJobResult:
    """Persist a new job (status PENDING) together with its outbox event and audit record.

    The three rows are committed in ONE transaction: either the job exists *and* is guaranteed
    to be published later, or nothing exists. No worker is needed for this to succeed.

    Idempotency: same key + same request => the original job (``created=False``);
    same key + different request => ``IdempotencyConflictError``.
    """
    payload, request_hash = request_fingerprint(request)
    jobs = JobRepository(session)
    values = {
        "job_type": request.job_type,
        "payload": payload,
        "request_hash": request_hash,
        "status": JobStatus.PENDING,
        "max_attempts": request.max_attempts or default_max_attempts,
        "idempotency_key": request.idempotency_key,
        "correlation_id": correlation_id,
    }

    try:
        for _ in range(_MAX_INSERT_PASSES):
            job = jobs.insert_if_absent(values)
            if job is not None:
                OutboxRepository(session).add_execute_requested(job.id, expected_attempt=1)
                AuditRepository(session).add(
                    actor_type=ActorType.ANONYMOUS,  # job submission is not authenticated
                    actor_id=None,
                    action="job.created",
                    entity_type="job",
                    entity_id=job.id,
                    correlation_id=correlation_id,
                    # Never the payload: it may be sensitive, and audit rows are permanent.
                    details={"job_type": request.job_type},
                )
                session.commit()
                return CreateJobResult(job=job, created=True)

            # Insert was skipped, so the idempotency key already exists. (Without a key nothing
            # can conflict, so reaching here without one is a bug, not a client error.)
            if request.idempotency_key is None:
                raise RuntimeError("insert skipped for a job without an idempotency key")
            existing = jobs.get_by_idempotency_key(request.idempotency_key)
            if existing is None:
                continue
            if existing.request_hash != request_hash:
                raise IdempotencyConflictError
            return CreateJobResult(job=existing, created=False)
        raise RuntimeError("could not resolve idempotency key after retries")
    except Exception:
        session.rollback()
        raise


def get_job(session: Session, job_id: uuid.UUID) -> Job:
    job = JobRepository(session).get(job_id)
    if job is None:
        raise JobNotFoundError(job_id)
    return job


def list_jobs(
    session: Session, filters: JobFilters, *, limit: int, offset: int
) -> tuple[list[Job], int]:
    return JobRepository(session).list(filters, limit=limit, offset=offset)


def list_attempts(session: Session, job_id: uuid.UUID) -> list[JobAttempt]:
    get_job(session, job_id)  # 404 for an unknown job, instead of an empty list
    return AttemptRepository(session).list_for_job(job_id)


# ====================================================================== actor
@dataclass(frozen=True)
class Actor:
    """Who performs a privileged action. ``ANONYMOUS`` only in local/test without keys."""

    type: ActorType
    id: str | None = None

    @property
    def label(self) -> str:
        return self.id or self.type.value.lower()


@contextmanager
def _unit_of_work(session: Session) -> Iterator[None]:
    """Commit on success, roll back on ANY error (including domain errors raised mid-way)."""
    try:
        yield
        session.commit()
    except Exception:
        session.rollback()
        raise


def _locked_job(session: Session, job_id: uuid.UUID) -> Job:
    job = JobRepository(session).get_for_update(job_id)
    if job is None:
        raise JobNotFoundError(job_id)
    return job


def _audit(
    session: Session,
    actor: Actor,
    action: str,
    job: Job,
    correlation_id: str | None,
    **details: object,
) -> None:
    AuditRepository(session).add(
        actor_type=actor.type,
        actor_id=actor.id,
        action=action,
        entity_type="job",
        entity_id=job.id,
        correlation_id=correlation_id,
        details={k: v for k, v in details.items() if v is not None},
    )


# ====================================================================== retry
@dataclass(frozen=True)
class RetryCommand:
    reason: str | None = None
    analysis_id: uuid.UUID | None = None
    # Optimistic concurrency: "retry only if the job still has this many attempts". Protects
    # against a double click retrying twice after the first retry already ran and failed again.
    expected_attempt_count: int | None = None


def retry_job(
    session: Session,
    job_id: uuid.UUID,
    command: RetryCommand,
    *,
    actor: Actor,
    correlation_id: str | None,
    extra_attempts: int,
) -> Job:
    """Manual retry of a FAILED / DEAD_LETTER job.

    Safe against concurrent and repeated requests: the job row is locked, so of two simultaneous
    requests one wins and the other sees PENDING and gets 409. The retry still obeys the policy:
    it grants a bounded number of extra attempts under the hard ceiling of 10 per job, and runs
    through the normal outbox -> worker path. An AI recommendation cannot change any of that.
    """
    with _unit_of_work(session):
        job = _locked_job(session, job_id)
        if job.status not in MANUALLY_RETRYABLE:
            raise InvalidStateError(
                f"Only FAILED or DEAD_LETTER jobs can be retried; this job is {job.status}."
            )
        if (
            command.expected_attempt_count is not None
            and command.expected_attempt_count != job.attempt_count
        ):
            raise StaleStateError(
                f"The job has {job.attempt_count} attempts, not {command.expected_attempt_count}; "
                "it changed since you last looked. Reload and try again."
            )
        new_max = manual_retry_budget(
            attempt_count=job.attempt_count, extra_attempts=extra_attempts
        )
        if new_max is None:
            raise InvalidStateError(
                f"The job has used the hard ceiling of {HARD_MAX_ATTEMPTS} attempts; submit a "
                "new job instead."
            )
        analysis: FailureAnalysis | None = None
        if command.analysis_id is not None:
            analysis = AnalysisRepository(session).get_for_update(command.analysis_id)
            if analysis is None or analysis.job_id != job.id:
                raise NotFoundError(f"Analysis {command.analysis_id} does not belong to this job.")
            analysis.action_attempted = True
            analysis.job_recovered = None

        from_status = job.status
        assert_transition(from_status, JobStatus.PENDING)
        job.status = JobStatus.PENDING
        job.max_attempts = new_max
        job.completed_at = None
        job.next_retry_at = None
        job.cancel_requested = False
        job.version += 1
        OutboxRepository(session).add_execute_requested(job.id, job.attempt_count + 1)
        RecoveryActionRepository(session).add(
            RecoveryAction(
                job_id=job.id,
                analysis_id=analysis.id if analysis else None,
                action_type=RecoveryActionType.MANUAL_RETRY,
                actor_type=actor.type,
                actor_id=actor.id,
                from_status=from_status,
                to_status=JobStatus.PENDING,
                reason=command.reason,
                details={"new_max_attempts": new_max, "attempt_count": job.attempt_count},
            )
        )
        _audit(
            session, actor, "job.retry_requested", job, correlation_id,
            analysis_id=str(analysis.id) if analysis else None, new_max_attempts=new_max,
        )  # fmt: skip
    return job


# ====================================================================== cancel
@dataclass(frozen=True)
class CancelResult:
    job: Job
    changed: bool  # False => repeated request; nothing new happened


def cancel_job(
    session: Session,
    job_id: uuid.UUID,
    *,
    reason: str | None,
    actor: Actor,
    correlation_id: str | None,
) -> CancelResult:
    """Cancel immediately when nothing is running; otherwise REQUEST cancellation, which the
    worker honours at the handler's next checkpoint (work in progress is never torn down
    mid-write). Repeating the request is harmless."""
    with _unit_of_work(session):
        job = _locked_job(session, job_id)
        if job.status == JobStatus.CANCELLED or (
            job.status == JobStatus.RUNNING and job.cancel_requested
        ):
            return CancelResult(job, changed=False)

        from_status = job.status
        if job.status in CANCELLABLE_NOW:
            assert_transition(from_status, JobStatus.CANCELLED)
            job.status = JobStatus.CANCELLED
            job.completed_at = max(datetime.now(UTC), job.started_at or datetime.now(UTC))
            job.next_retry_at = None
            action = RecoveryActionType.CANCELLED
        elif job.status == JobStatus.RUNNING:
            job.cancel_requested = True
            action = RecoveryActionType.CANCEL_REQUESTED
        else:
            raise InvalidStateError(f"A {job.status} job cannot be cancelled.")
        job.version += 1
        RecoveryActionRepository(session).add(
            RecoveryAction(
                job_id=job.id,
                action_type=action,
                actor_type=actor.type,
                actor_id=actor.id,
                from_status=from_status,
                to_status=job.status,
                reason=reason,
            )
        )
        _audit(session, actor, f"job.{action.value.lower()}", job, correlation_id)
    return CancelResult(job, changed=True)


# ====================================================================== analysis
ANALYSIS_DEDUP_WINDOW = timedelta(seconds=60)


@dataclass(frozen=True)
class AnalysisRequestResult:
    job: Job
    deduplicated: bool


def request_analysis(
    session: Session, job_id: uuid.UUID, *, actor: Actor, correlation_id: str | None
) -> AnalysisRequestResult:
    """Queue an asynchronous analysis (202). Requests within 60 s of a previous one for the same
    job are coalesced, so hammering the endpoint cannot run up model costs."""
    with _unit_of_work(session):
        job = _locked_job(session, job_id)  # serializes concurrent requests for this job
        if not failed_attempts(AttemptRepository(session).list_for_job(job_id)):
            raise InvalidStateError("This job has no failed attempt to analyze.")
        outbox = OutboxRepository(session)
        since = datetime.now(UTC) - ANALYSIS_DEDUP_WINDOW
        if outbox.recent_event_exists(job.id, ANALYSIS_REQUESTED, since=since):
            return AnalysisRequestResult(job, deduplicated=True)
        outbox.add_analysis_requested(job.id, requested_by=actor.label)
        _audit(session, actor, "analysis.requested", job, correlation_id)
    return AnalysisRequestResult(job, deduplicated=False)


def get_latest_analysis(session: Session, job_id: uuid.UUID) -> FailureAnalysis:
    get_job(session, job_id)
    analysis = AnalysisRepository(session).latest_for_job(job_id)
    if analysis is None:
        raise AnalysisNotFoundError(job_id)
    return analysis


def list_analyses(session: Session, job_id: uuid.UUID) -> list[FailureAnalysis]:
    get_job(session, job_id)
    return AnalysisRepository(session).list_for_job(job_id)


def submit_feedback(
    session: Session,
    job_id: uuid.UUID,
    analysis_id: uuid.UUID,
    *,
    rating: FeedbackRating,
    comment: str | None,
    actor: Actor,
    correlation_id: str | None,
) -> FailureAnalysis:
    with _unit_of_work(session):
        job = _locked_job(session, job_id)
        analysis = AnalysisRepository(session).get_for_update(analysis_id)
        if analysis is None or analysis.job_id != job.id:
            raise NotFoundError(f"Analysis {analysis_id} was not found for this job.")
        analysis.feedback_rating = rating
        analysis.feedback_comment = comment
        analysis.feedback_by = actor.label[:128]
        analysis.feedback_at = datetime.now(UTC)
        _audit(
            session, actor, "analysis.feedback", job, correlation_id,
            analysis_id=str(analysis.id), rating=rating.value,
        )  # fmt: skip
    return analysis


# ====================================================================== reads
def list_recovery_actions(session: Session, job_id: uuid.UUID) -> list[RecoveryAction]:
    get_job(session, job_id)
    return RecoveryActionRepository(session).list_for_job(job_id)


def get_result(session: Session, job_id: uuid.UUID) -> JobResult:
    get_job(session, job_id)
    result = ResultRepository(session).get(job_id)
    if result is None:
        raise NotFoundError(f"Job {job_id} has no result (it has not succeeded).")
    return result
