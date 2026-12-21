import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

from rescueai.db.enums import AnalysisSource, FeedbackRating, RecommendedAction


class AnalysisResponse(BaseModel):
    """A diagnosis. ``confidence`` is a subjective/heuristic estimate, NOT a calibrated
    probability. ``recommended_action`` is advice; nothing is executed automatically."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_id: uuid.UUID
    attempt_id: uuid.UUID | None
    source: AnalysisSource
    fallback_reason: str | None
    category: str
    root_cause: str
    evidence: list[str]
    recommended_action_code: RecommendedAction
    recommended_action: str
    confidence: Decimal
    requires_human_approval: bool
    model_name: str | None
    prompt_version: str | None
    input_tokens: int | None
    output_tokens: int | None
    action_attempted: bool
    job_recovered: bool | None
    feedback_rating: FeedbackRating | None
    feedback_comment: str | None
    feedback_by: str | None
    feedback_at: datetime | None
    analyzed_at: datetime


class AnalysisList(BaseModel):
    job_id: uuid.UUID
    items: list[AnalysisResponse]


class AnalysisAccepted(BaseModel):
    job_id: uuid.UUID
    status: Literal["queued"] = "queued"
    deduplicated: bool
    message: str


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: FeedbackRating
    comment: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None
