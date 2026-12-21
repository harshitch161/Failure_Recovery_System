import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from rescueai.db.models import FailureAnalysis


class AnalysisRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def insert_if_absent(self, values: dict[str, Any]) -> FailureAnalysis | None:
        """Insert unless an analysis with the same ``request_id`` exists (duplicate delivery)."""
        return (
            self._session.execute(
                pg_insert(FailureAnalysis)
                .values(**values)
                .on_conflict_do_nothing(index_elements=[FailureAnalysis.request_id])
                .returning(FailureAnalysis)
            )
            .scalars()
            .first()
        )

    def exists_for_request(self, request_id: uuid.UUID) -> bool:
        return (
            self._session.scalars(
                select(FailureAnalysis.id).where(FailureAnalysis.request_id == request_id)
            ).first()
            is not None
        )

    def get(self, analysis_id: uuid.UUID) -> FailureAnalysis | None:
        return self._session.get(FailureAnalysis, analysis_id)

    def get_for_update(self, analysis_id: uuid.UUID) -> FailureAnalysis | None:
        return self._session.scalars(
            select(FailureAnalysis)
            .where(FailureAnalysis.id == analysis_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()

    def latest_for_job(self, job_id: uuid.UUID) -> FailureAnalysis | None:
        return self._session.scalars(
            select(FailureAnalysis)
            .where(FailureAnalysis.job_id == job_id)
            .order_by(FailureAnalysis.created_at.desc(), FailureAnalysis.id.desc())
            .limit(1)
        ).first()

    def list_for_job(self, job_id: uuid.UUID) -> list[FailureAnalysis]:
        return list(
            self._session.scalars(
                select(FailureAnalysis)
                .where(FailureAnalysis.job_id == job_id)
                .order_by(FailureAnalysis.created_at.desc(), FailureAnalysis.id.desc())
            )
        )

    def record_outcome(self, job_id: uuid.UUID, *, recovered: bool) -> None:
        """Close the loop on recommendations that a human acted on: did the job recover?"""
        self._session.execute(
            update(FailureAnalysis)
            .where(
                FailureAnalysis.job_id == job_id,
                FailureAnalysis.action_attempted.is_(True),
                FailureAnalysis.job_recovered.is_(None),
            )
            .values(job_recovered=recovered)
        )
