from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class MetricsSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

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


class WhoAmI(BaseModel):
    auth_required: bool
    authenticated: bool
    actor_type: str
    actor_id: str | None
