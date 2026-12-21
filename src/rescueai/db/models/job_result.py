import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from rescueai.db.base import Base


class JobResult(Base):
    """The business output of a successful job. One row per job (the primary key IS the job id),
    written in the same transaction that marks the job SUCCEEDED, with ON CONFLICT DO NOTHING:
    a duplicate execution can never store a second result."""

    __tablename__ = "job_results"

    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT"), primary_key=True
    )
    attempt_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("job_attempts.id", ondelete="RESTRICT")
    )
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (CheckConstraint("jsonb_typeof(result) = 'object'", name="result_is_object"),)


class EtlBatch(Base):
    """Simulated warehouse load. Each batch is committed independently (like a real external
    sink), so it SURVIVES a crash of the attempt that wrote it. The (job_id, batch_number) key
    plus ON CONFLICT DO NOTHING makes re-running an interrupted load idempotent: batches already
    loaded are skipped, never duplicated."""

    __tablename__ = "etl_batches"

    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("jobs.id", ondelete="RESTRICT"), primary_key=True
    )
    batch_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    row_count: Mapped[int] = mapped_column(Integer)
    attempt_number: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("batch_number >= 1", name="batch_number_positive"),
        CheckConstraint("row_count >= 0", name="row_count_non_negative"),
    )
