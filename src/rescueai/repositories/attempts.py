import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from rescueai.db.enums import AttemptStatus
from rescueai.db.models import JobAttempt


class AttemptRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list_for_job(self, job_id: uuid.UUID) -> list[JobAttempt]:
        """Attempts in execution order (served by the unique (job_id, attempt_number) index)."""
        return list(
            self._session.scalars(
                select(JobAttempt)
                .where(JobAttempt.job_id == job_id)
                .order_by(JobAttempt.attempt_number)
            )
        )

    def add(self, attempt: JobAttempt) -> JobAttempt:
        self._session.add(attempt)
        self._session.flush()  # surface uq_job_attempts_one_running_per_job immediately
        return attempt

    def get_for_update(self, attempt_id: uuid.UUID) -> JobAttempt | None:
        return self._session.scalars(
            select(JobAttempt)
            .where(JobAttempt.id == attempt_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()

    def running_for_job(self, job_id: uuid.UUID) -> JobAttempt | None:
        return self._session.scalars(
            select(JobAttempt).where(
                JobAttempt.job_id == job_id, JobAttempt.status == AttemptStatus.RUNNING
            )
        ).first()

    def latest_for_job(self, job_id: uuid.UUID) -> JobAttempt | None:
        return self._session.scalars(
            select(JobAttempt)
            .where(JobAttempt.job_id == job_id)
            .order_by(JobAttempt.attempt_number.desc())
            .limit(1)
        ).first()
