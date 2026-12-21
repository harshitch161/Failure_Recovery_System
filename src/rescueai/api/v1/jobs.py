import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response

from rescueai.api.auth import OperatorDep
from rescueai.api.deps import SessionDep
from rescueai.core.config import get_settings
from rescueai.repositories.jobs import JobFilters
from rescueai.schemas.actions import (
    CancelRequest,
    JobResultResponse,
    RecoveryActionList,
    RecoveryActionResponse,
    RetryRequest,
)
from rescueai.schemas.analysis import (
    AnalysisAccepted,
    AnalysisList,
    AnalysisResponse,
    FeedbackRequest,
)
from rescueai.schemas.attempt import AttemptList, AttemptResponse
from rescueai.schemas.common import ErrorResponse
from rescueai.schemas.job import JobCreate, JobDetail, JobList, JobListParams, JobSummary
from rescueai.services import job_service
from rescueai.services.job_service import RetryCommand

router = APIRouter(prefix="/jobs", tags=["jobs"])

_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {"model": ErrorResponse, "description": "Job not found"}
}
_PRIVILEGED: dict[int | str, dict[str, Any]] = {
    **_NOT_FOUND,
    401: {"model": ErrorResponse, "description": "Missing or invalid X-API-Key"},
    409: {"model": ErrorResponse, "description": "The job's state does not allow this"},
    503: {"model": ErrorResponse, "description": "Auth not configured (production)"},
}


def _correlation_id(request: Request) -> str | None:
    return getattr(request.state, "correlation_id", None)


@router.post(
    "",
    status_code=202,
    response_model=JobDetail,
    summary="Submit a job",
    responses={
        200: {"model": JobDetail, "description": "Idempotent replay: the existing job"},
        409: {
            "model": ErrorResponse,
            "description": "Idempotency key reused with a different request",
        },
        422: {"model": ErrorResponse, "description": "Invalid request"},
    },
)
def create_job(
    body: JobCreate, request: Request, response: Response, session: SessionDep
) -> JobDetail:
    """Persist a job and return **202 Accepted** (it is accepted for later asynchronous work).

    Send an `idempotency_key` to make retries of this call safe: the same key with the same
    request returns the original job (**200**, header `Idempotent-Replayed: true`); the same key
    with a different request is rejected with **409**.
    """
    result = job_service.create_job(
        session,
        body,
        correlation_id=getattr(request.state, "correlation_id", None),
        default_max_attempts=get_settings().default_max_attempts,
    )
    if result.created:
        response.headers["Location"] = f"/api/v1/jobs/{result.job.id}"
    else:
        response.status_code = 200
        response.headers["Idempotent-Replayed"] = "true"
    return JobDetail.model_validate(result.job)


@router.get("", response_model=JobList, summary="List jobs")
def list_jobs(params: Annotated[JobListParams, Query()], session: SessionDep) -> JobList:
    """Newest first. Filter by status, job type and creation time; paginate with limit/offset."""
    jobs, total = job_service.list_jobs(
        session,
        JobFilters(
            status=params.status,
            job_type=params.job_type,
            created_after=params.created_after,
            created_before=params.created_before,
        ),
        limit=params.limit,
        offset=params.offset,
    )
    return JobList(
        items=[JobSummary.model_validate(job) for job in jobs],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


@router.get("/{job_id}", response_model=JobDetail, responses=_NOT_FOUND, summary="Get a job")
def get_job(job_id: uuid.UUID, session: SessionDep) -> JobDetail:
    return JobDetail.model_validate(job_service.get_job(session, job_id))


@router.get(
    "/{job_id}/attempts",
    response_model=AttemptList,
    responses=_NOT_FOUND,
    summary="Execution attempt history of a job",
)
def list_attempts(job_id: uuid.UUID, session: SessionDep) -> AttemptList:
    attempts = job_service.list_attempts(session, job_id)
    return AttemptList(job_id=job_id, items=[AttemptResponse.model_validate(a) for a in attempts])


@router.post(
    "/{job_id}/retry",
    status_code=202,
    response_model=JobDetail,
    responses=_PRIVILEGED,
    summary="Manually retry a FAILED or DEAD_LETTER job",
)
def retry_job(
    job_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    actor: OperatorDep,
    body: RetryRequest | None = None,
) -> JobDetail:
    """Requires `X-API-Key`. Grants a bounded number of extra attempts (hard ceiling: 10 per job)
    and queues the job again. Concurrent or repeated requests: exactly one succeeds, the others
    get **409**. Send `expected_attempt_count` to make a retry conditional on what you last saw."""
    body = body or RetryRequest()
    job = job_service.retry_job(
        session,
        job_id,
        RetryCommand(
            reason=body.reason,
            analysis_id=body.analysis_id,
            expected_attempt_count=body.expected_attempt_count,
        ),
        actor=actor,
        correlation_id=_correlation_id(request),
        extra_attempts=get_settings().manual_retry_extra_attempts,
    )
    return JobDetail.model_validate(job)


@router.post(
    "/{job_id}/cancel",
    status_code=202,
    response_model=JobDetail,
    responses={**_PRIVILEGED, 200: {"model": JobDetail, "description": "Already cancelled"}},
    summary="Cancel a job",
)
def cancel_job(
    job_id: uuid.UUID,
    request: Request,
    response: Response,
    session: SessionDep,
    actor: OperatorDep,
    body: CancelRequest | None = None,
) -> JobDetail:
    """Requires `X-API-Key`. A job that is not running is cancelled at once. A RUNNING job gets
    `cancel_requested: true` and stops at its next safe checkpoint (**202**: poll the job).
    Repeating the request returns **200** with no further effect."""
    result = job_service.cancel_job(
        session,
        job_id,
        reason=(body.reason if body else None),
        actor=actor,
        correlation_id=_correlation_id(request),
    )
    if not result.changed:
        response.status_code = 200
    return JobDetail.model_validate(result.job)


@router.get(
    "/{job_id}/recovery-actions",
    response_model=RecoveryActionList,
    responses=_NOT_FOUND,
    summary="Recovery decisions taken for a job (oldest first)",
)
def list_recovery_actions(job_id: uuid.UUID, session: SessionDep) -> RecoveryActionList:
    actions = job_service.list_recovery_actions(session, job_id)
    return RecoveryActionList(
        job_id=job_id, items=[RecoveryActionResponse.model_validate(a) for a in actions]
    )


@router.get(
    "/{job_id}/result",
    response_model=JobResultResponse,
    responses=_NOT_FOUND,
    summary="Business output of a SUCCEEDED job",
)
def get_result(job_id: uuid.UUID, session: SessionDep) -> JobResultResponse:
    return JobResultResponse.model_validate(job_service.get_result(session, job_id))


@router.post(
    "/{job_id}/analyze",
    status_code=202,
    response_model=AnalysisAccepted,
    responses=_PRIVILEGED,
    summary="Request an AI failure analysis (asynchronous)",
)
def analyze_job(
    job_id: uuid.UUID, request: Request, session: SessionDep, actor: OperatorDep
) -> AnalysisAccepted:
    """Requires `X-API-Key`. Returns **202**; poll `GET /jobs/{id}/analysis`. Requests within
    60 s of the previous one are coalesced (`deduplicated: true`)."""
    result = job_service.request_analysis(
        session, job_id, actor=actor, correlation_id=_correlation_id(request)
    )
    return AnalysisAccepted(
        job_id=job_id,
        deduplicated=result.deduplicated,
        message=(
            "An analysis was requested recently; it is already queued."
            if result.deduplicated
            else "Analysis queued. Poll GET /api/v1/jobs/{job_id}/analysis."
        ),
    )


@router.get(
    "/{job_id}/analysis",
    response_model=AnalysisResponse,
    responses={404: {"model": ErrorResponse, "description": "Job or analysis not found"}},
    summary="Latest failure analysis of a job",
)
def get_analysis(job_id: uuid.UUID, session: SessionDep) -> AnalysisResponse:
    return AnalysisResponse.model_validate(job_service.get_latest_analysis(session, job_id))


@router.get(
    "/{job_id}/analyses",
    response_model=AnalysisList,
    responses=_NOT_FOUND,
    summary="All analyses of a job (newest first)",
)
def list_analyses(job_id: uuid.UUID, session: SessionDep) -> AnalysisList:
    items = job_service.list_analyses(session, job_id)
    return AnalysisList(job_id=job_id, items=[AnalysisResponse.model_validate(a) for a in items])


@router.post(
    "/{job_id}/analyses/{analysis_id}/feedback",
    response_model=AnalysisResponse,
    responses=_PRIVILEGED,
    summary="Rate a diagnosis",
)
def submit_feedback(
    job_id: uuid.UUID,
    analysis_id: uuid.UUID,
    body: FeedbackRequest,
    request: Request,
    session: SessionDep,
    actor: OperatorDep,
) -> AnalysisResponse:
    """Requires `X-API-Key`. Overwrites earlier feedback on the same analysis."""
    analysis = job_service.submit_feedback(
        session,
        job_id,
        analysis_id,
        rating=body.rating,
        comment=body.comment or None,
        actor=actor,
        correlation_id=_correlation_id(request),
    )
    return AnalysisResponse.model_validate(analysis)
