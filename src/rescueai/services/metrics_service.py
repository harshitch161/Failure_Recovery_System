"""Operational metrics, computed from PostgreSQL (the source of truth).

Definitions (all counts are over the OBSERVATION WINDOW = jobs created in the last
``window_hours``; attempts and analyses belong to those jobs):

* ``jobs_by_status``    - current status of each job in the window.
* ``retries``           - attempts with ``attempt_number > 1`` (each one is a retry).
* ``failed_attempts``   - attempts that ended FAILED, TIMED_OUT or INTERRUPTED.
* ``recovery_rate``     - recovered / jobs_with_failures, where
      jobs_with_failures = jobs in a FINAL state with at least one failed attempt, and
      recovered          = those of them that ended SUCCEEDED.
  Jobs still in flight are excluded from BOTH numerator and denominator (their outcome is not
  known yet). ``null`` when the denominator is 0. Split into automatic (no manual retry) and
  manual recoveries.
* ``durations``         - successful ATTEMPT durations (ms): count, mean, p50, p95, max.
* ``outbox``            - NOT windowed: current backlog of unpublished events and the age of the
                          oldest (a growing age means the dispatcher or Redis is down).
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, exists, func, select
from sqlalchemy.orm import Session

from rescueai.db.enums import FINAL_STATUSES, AttemptStatus, JobStatus, RecoveryActionType
from rescueai.db.models import FailureAnalysis, Job, JobAttempt, OutboxEvent, RecoveryAction

_FAILED_ATTEMPT = (AttemptStatus.FAILED, AttemptStatus.TIMED_OUT, AttemptStatus.INTERRUPTED)


@dataclass(frozen=True)
class MetricsSummary:
    window_hours: int
    window_start: datetime
    generated_at: datetime
    jobs_total: int
    jobs_by_status: dict[str, int]
    attempts_total: int
    retries: int
    failed_attempts: int
    failures_by_error_type: list[dict[str, Any]]
    failure_categories: list[dict[str, Any]]
    jobs_with_failures: int
    recovered: int
    recovered_automatically: int
    recovered_manually: int
    recovery_rate: float | None
    durations: dict[str, float | int | None]
    analyses_by_source: dict[str, int]
    analysis_feedback: dict[str, int]
    outbox_unpublished: int
    outbox_oldest_unpublished_age_seconds: float | None


def summarize(
    session: Session, *, window_hours: int, now: datetime | None = None
) -> MetricsSummary:
    now = now or datetime.now(UTC)
    start = now - timedelta(hours=window_hours)
    in_window = Job.created_at >= start
    window_job_ids = select(Job.id).where(in_window)

    by_status = {s.value: 0 for s in JobStatus}
    for status, n in session.execute(
        select(Job.status, func.count()).where(in_window).group_by(Job.status)
    ):
        by_status[str(status)] = int(n)

    attempts_total, retries, failed = session.execute(
        select(
            func.count(),
            func.count().filter(JobAttempt.attempt_number > 1),
            func.count().filter(JobAttempt.status.in_(_FAILED_ATTEMPT)),
        ).where(JobAttempt.job_id.in_(window_job_ids))
    ).one()

    by_error = [
        {"error_type": error_type, "count": int(n)}
        for error_type, n in session.execute(
            select(JobAttempt.error_type, func.count())
            .where(
                JobAttempt.job_id.in_(window_job_ids),
                JobAttempt.status.in_(_FAILED_ATTEMPT),
            )
            .group_by(JobAttempt.error_type)
            .order_by(func.count().desc(), JobAttempt.error_type)
            .limit(10)
        )
    ]

    # Latest analysis per job (DISTINCT ON), then count categories.
    latest = (
        select(FailureAnalysis.job_id, FailureAnalysis.category)
        .where(FailureAnalysis.job_id.in_(window_job_ids))
        .distinct(FailureAnalysis.job_id)
        .order_by(FailureAnalysis.job_id, FailureAnalysis.created_at.desc())
        .subquery()
    )
    categories = [
        {"category": category, "count": int(n)}
        for category, n in session.execute(
            select(latest.c.category, func.count())
            .group_by(latest.c.category)
            .order_by(func.count().desc(), latest.c.category)
        )
    ]

    had_failure = exists().where(
        JobAttempt.job_id == Job.id, JobAttempt.status.in_(_FAILED_ATTEMPT)
    )
    manual = exists().where(
        RecoveryAction.job_id == Job.id,
        RecoveryAction.action_type == RecoveryActionType.MANUAL_RETRY,
    )
    final_with_failure = and_(in_window, Job.status.in_(FINAL_STATUSES), had_failure)
    jobs_with_failures, recovered, recovered_manual = session.execute(
        select(
            func.count(),
            func.count().filter(Job.status == JobStatus.SUCCEEDED),
            func.count().filter(and_(Job.status == JobStatus.SUCCEEDED, manual)),
        ).where(final_with_failure)
    ).one()

    d_count, d_mean, d_p50, d_p95, d_max = session.execute(
        select(
            func.count(JobAttempt.duration_ms),
            func.avg(JobAttempt.duration_ms),
            func.percentile_cont(0.5).within_group(JobAttempt.duration_ms),
            func.percentile_cont(0.95).within_group(JobAttempt.duration_ms),
            func.max(JobAttempt.duration_ms),
        ).where(
            JobAttempt.job_id.in_(window_job_ids),
            JobAttempt.status == AttemptStatus.SUCCEEDED,
        )
    ).one()

    sources = {"llm": 0, "fallback": 0}
    for source, n in session.execute(
        select(FailureAnalysis.source, func.count())
        .where(FailureAnalysis.job_id.in_(window_job_ids))
        .group_by(FailureAnalysis.source)
    ):
        sources[str(source)] = int(n)
    feedback = {"helpful": 0, "not_helpful": 0, "incorrect": 0}
    for rating, n in session.execute(
        select(FailureAnalysis.feedback_rating, func.count())
        .where(
            FailureAnalysis.job_id.in_(window_job_ids),
            FailureAnalysis.feedback_rating.is_not(None),
        )
        .group_by(FailureAnalysis.feedback_rating)
    ):
        feedback[str(rating)] = int(n)

    unpublished, oldest = session.execute(
        select(func.count(), func.min(OutboxEvent.created_at)).where(
            OutboxEvent.published_at.is_(None)
        )
    ).one()

    def _round(value: Any) -> float | None:
        return None if value is None else round(float(value), 1)

    return MetricsSummary(
        window_hours=window_hours,
        window_start=start,
        generated_at=now,
        jobs_total=sum(by_status.values()),
        jobs_by_status=by_status,
        attempts_total=int(attempts_total),
        retries=int(retries),
        failed_attempts=int(failed),
        failures_by_error_type=by_error,
        failure_categories=categories,
        jobs_with_failures=int(jobs_with_failures),
        recovered=int(recovered),
        recovered_automatically=int(recovered) - int(recovered_manual),
        recovered_manually=int(recovered_manual),
        recovery_rate=(
            round(int(recovered) / int(jobs_with_failures), 4) if jobs_with_failures else None
        ),
        durations={
            "count": int(d_count),
            "mean_ms": _round(d_mean),
            "p50_ms": _round(d_p50),
            "p95_ms": _round(d_p95),
            "max_ms": None if d_max is None else int(d_max),
        },
        analyses_by_source=sources,
        analysis_feedback=feedback,
        outbox_unpublished=int(unpublished),
        outbox_oldest_unpublished_age_seconds=(
            None if oldest is None else round(max(0.0, (now - oldest).total_seconds()), 1)
        ),
    )
