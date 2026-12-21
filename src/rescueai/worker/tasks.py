"""Celery task definitions: thin adapters from a message to a service call."""

import os
import socket
import uuid
from functools import lru_cache
from typing import Any

from celery import Task
from celery.signals import setup_logging, worker_process_init
from sqlalchemy.exc import OperationalError

from rescueai.ai.service import AnalysisService
from rescueai.core.config import get_settings
from rescueai.core.logging import configure_logging, get_logger
from rescueai.db.session import dispose_engine, get_sessionmaker
from rescueai.services.execution import JobExecutor
from rescueai.worker.celery_app import ANALYZE_TASK, EXECUTE_TASK, celery_app

logger = get_logger(__name__)

# PostgreSQL unreachable at claim/finish time: retry the MESSAGE with a delay. The job stays in
# its last committed state; if the outage outlasts these retries the sweepers re-dispatch it.
DB_RETRY_COUNTDOWN_SECONDS = 5
DB_MAX_RETRIES = 12


@setup_logging.connect
def _configure_worker_logging(**_kwargs: Any) -> None:
    settings = get_settings()
    configure_logging(level=settings.log_level, json_logs=settings.use_json_logs)


@worker_process_init.connect
def _reset_connections_after_fork(**_kwargs: Any) -> None:
    # A forked child must never reuse the parent's pooled DB sockets.
    dispose_engine()
    worker_id.cache_clear()


@lru_cache
def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"[:128]


@celery_app.task(name=EXECUTE_TASK, bind=True, max_retries=DB_MAX_RETRIES)
def execute_job(self: Task, job_id: str, expected_attempt: int | None = None) -> dict[str, Any]:
    executor = JobExecutor(
        settings=get_settings(), session_factory=get_sessionmaker(), worker_id=worker_id()
    )
    try:
        result = executor.execute(uuid.UUID(job_id), expected_attempt)
    except OperationalError as exc:
        logger.warning("execute_job_db_unavailable", job_id=job_id, retry=self.request.retries)
        raise self.retry(exc=exc, countdown=DB_RETRY_COUNTDOWN_SECONDS) from exc
    return {"outcome": result.outcome, "detail": result.detail}


@celery_app.task(name=ANALYZE_TASK, bind=True, max_retries=DB_MAX_RETRIES)
def analyze_job(
    self: Task, job_id: str, request_id: str, requested_by: str = "system"
) -> dict[str, Any]:
    service = AnalysisService.from_settings(get_settings(), get_sessionmaker())
    try:
        analysis_id = service.analyze(
            uuid.UUID(job_id), request_id=uuid.UUID(request_id), requested_by=requested_by
        )
    except OperationalError as exc:
        raise self.retry(exc=exc, countdown=DB_RETRY_COUNTDOWN_SECONDS) from exc
    return {"analysis_id": str(analysis_id) if analysis_id else None}
