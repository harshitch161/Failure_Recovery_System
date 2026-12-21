import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from rescueai.db.models import JobResult, RecoveryAction


class RecoveryActionRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, action: RecoveryAction) -> RecoveryAction:
        self._session.add(action)
        return action

    def list_for_job(self, job_id: uuid.UUID) -> list[RecoveryAction]:
        return list(
            self._session.scalars(
                select(RecoveryAction)
                .where(RecoveryAction.job_id == job_id)
                .order_by(RecoveryAction.created_at, RecoveryAction.id)
            )
        )


class ResultRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def insert_if_absent(
        self, job_id: uuid.UUID, attempt_id: uuid.UUID, result: dict[str, Any]
    ) -> bool:
        """Store the job's result once. Returns False if a result already existed."""
        inserted = self._session.execute(
            pg_insert(JobResult)
            .values(job_id=job_id, attempt_id=attempt_id, result=result)
            .on_conflict_do_nothing(index_elements=[JobResult.job_id])
            .returning(JobResult.job_id)
        ).first()
        return inserted is not None

    def get(self, job_id: uuid.UUID) -> JobResult | None:
        return self._session.get(JobResult, job_id)
