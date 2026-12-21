from typing import Annotated

from fastapi import APIRouter, Query

from rescueai.api.deps import SessionDep
from rescueai.schemas.metrics import MetricsSummaryResponse
from rescueai.services import metrics_service

router = APIRouter(prefix="/metrics", tags=["metrics"])


@router.get("/summary", response_model=MetricsSummaryResponse, summary="Operational metrics")
def metrics_summary(
    session: SessionDep,
    window_hours: Annotated[int, Query(ge=1, le=720, description="Observation window")] = 24,
) -> MetricsSummaryResponse:
    """Counts by status, retries, failures by error type and AI category, recovery rate and
    attempt-duration percentiles for jobs created in the last `window_hours`. See the docs for
    exact definitions (recovery rate excludes jobs that are still in flight)."""
    return MetricsSummaryResponse.model_validate(
        metrics_service.summarize(session, window_hours=window_hours)
    )
