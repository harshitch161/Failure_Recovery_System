"""Data access for jobs. Repositories only talk SQL; they never commit (the service owns the
transaction) and contain no business rules."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from rescueai.db.enums import JobStatus, JobType
from rescueai.db.models import Job


@dataclass(frozen=True)
class JobFilters:
    status: JobStatus | None = None
    job_type: JobType | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None


class JobRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def insert_if_absent(self, values: dict[str, Any]) -> Job | None:
        """Insert a job; return it, or ``None`` if the idempotency key already exists.

        ``INSERT ... ON CONFLICT DO NOTHING`` is atomic: two concurrent requests with the same
        key cannot both insert, and the loser gets ``None`` instead of an exception (which would
        poison the surrounding transaction). If another transaction holds an uncommitted row
        with the same key, PostgreSQL makes this statement wait for it to finish first.
        """
        statement = (
            pg_insert(Job)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[Job.idempotency_key])
            .returning(Job)
        )
        return self._session.execute(statement).scalars().first()

    def get(self, job_id: uuid.UUID) -> Job | None:
        return self._session.get(Job, job_id)

    def get_for_update(self, job_id: uuid.UUID) -> Job | None:
        """Read the job and lock its row until the transaction ends (``SELECT ... FOR UPDATE``).

        Every state change goes through this lock, so two actors (a worker finishing, the
        sweeper, a human pressing retry) can never interleave their read-modify-write cycles.
        ``populate_existing`` refreshes an object already in the session with the locked row.
        """
        return self._session.scalars(
            select(Job)
            .where(Job.id == job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()

    def _locked_batch(self, *conditions: Any, order_by: Any, limit: int) -> list[Job]:
        """Lock up to ``limit`` matching rows, SKIPPING rows another transaction already holds.

        ``SKIP LOCKED`` lets several dispatcher processes work the same queue without blocking
        each other or processing the same job twice.
        """
        return list(
            self._session.scalars(
                select(Job)
                .where(*conditions)
                .order_by(order_by)
                .limit(limit)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        )

    def due_retries(self, now: datetime, *, limit: int) -> list[Job]:
        return self._locked_batch(
            Job.status == JobStatus.RETRY_SCHEDULED,
            Job.next_retry_at <= now,
            order_by=Job.next_retry_at,
            limit=limit,
        )

    def stale_running(self, cutoff: datetime, *, limit: int) -> list[Job]:
        """RUNNING jobs whose worker stopped heart-beating before ``cutoff``."""
        return self._locked_batch(
            Job.status == JobStatus.RUNNING,
            func.coalesce(Job.heartbeat_at, Job.locked_at, Job.updated_at) < cutoff,
            order_by=Job.heartbeat_at,
            limit=limit,
        )

    def stale_queued(self, cutoff: datetime, *, limit: int) -> list[Job]:
        """QUEUED jobs no worker picked up since ``cutoff`` (lost or purged broker message)."""
        return self._locked_batch(
            Job.status == JobStatus.QUEUED,
            Job.updated_at < cutoff,
            order_by=Job.updated_at,
            limit=limit,
        )

    def mark_queued_if_pending(self, job_id: uuid.UUID) -> bool:
        """PENDING -> QUEUED after the execute message was handed to the broker. A no-op (False)
        if a worker already claimed the job, which can happen because publishing comes first."""
        result = self._session.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.PENDING)
            .values(status=JobStatus.QUEUED, version=Job.version + 1)
        )
        return bool(result.rowcount)  # type: ignore[attr-defined]

    def heartbeat(self, job_id: uuid.UUID, worker_id: str, now: datetime) -> bool | None:
        """Refresh the lease of a running job. Returns ``cancel_requested``, or ``None`` if this
        worker no longer owns the job (the sweeper took it over, or it finished)."""
        row = self._session.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.RUNNING, Job.locked_by == worker_id)
            .values(heartbeat_at=now)
            .returning(Job.cancel_requested)
        ).first()
        return None if row is None else bool(row[0])

    def get_by_idempotency_key(self, key: str) -> Job | None:
        return self._session.scalars(select(Job).where(Job.idempotency_key == key)).first()

    def list(self, filters: JobFilters, *, limit: int, offset: int) -> tuple[list[Job], int]:
        """Return (page of jobs, total matching). Newest first; ``id`` breaks timestamp ties so
        the order is total and pages are stable."""
        conditions = []
        if filters.status is not None:
            conditions.append(Job.status == filters.status)
        if filters.job_type is not None:
            conditions.append(Job.job_type == filters.job_type)
        if filters.created_after is not None:
            conditions.append(Job.created_at >= filters.created_after)
        if filters.created_before is not None:
            conditions.append(Job.created_at < filters.created_before)

        total = self._session.scalar(select(func.count()).select_from(Job).where(*conditions)) or 0
        items = self._session.scalars(
            select(Job)
            .where(*conditions)
            .order_by(Job.created_at.desc(), Job.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()
        return list(items), total
