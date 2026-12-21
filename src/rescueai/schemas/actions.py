import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from rescueai.db.enums import ActorType, JobStatus, RecoveryActionType

Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class RetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason | None = None
    analysis_id: uuid.UUID | None = Field(
        default=None, description="The analysis whose recommendation this retry acts on."
    )
    expected_attempt_count: int | None = Field(
        default=None,
        ge=0,
        le=10,
        description="Retry only if the job still has this many attempts (409 otherwise).",
    )


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason | None = None


class RecoveryActionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    action_type: RecoveryActionType
    actor_type: ActorType
    actor_id: str | None
    from_status: JobStatus | None
    to_status: JobStatus
    reason: str | None
    analysis_id: uuid.UUID | None
    attempt_id: uuid.UUID | None
    scheduled_for: datetime | None
    details: dict[str, Any]
    created_at: datetime


class RecoveryActionList(BaseModel):
    job_id: uuid.UUID
    items: list[RecoveryActionResponse]


class JobResultResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    job_id: uuid.UUID
    attempt_id: uuid.UUID | None
    result: dict[str, Any]
    created_at: datetime
