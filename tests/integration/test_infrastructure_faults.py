"""Redis / PostgreSQL outages (real processes, controlled fault injection)."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from celery import Celery
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from rescueai.core.config import get_settings
from rescueai.core.redis import close_redis
from rescueai.db.session import get_sessionmaker
from rescueai.main import create_app
from rescueai.services.dispatcher import relay_outbox
from rescueai.services.execution import ExecutionResult, JobExecutor, Outcome
from rescueai.worker.publisher import CeleryPublisher
from tests.integration.pipeline import Pipeline, job_row, submit

pytestmark = pytest.mark.integration


@pytest.fixture
def redis_down(app_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")  # nothing listens there
    monkeypatch.setenv("HEALTH_CHECK_TIMEOUT_SECONDS", "0.5")
    get_settings.cache_clear()
    close_redis()
    yield
    close_redis()
    get_settings.cache_clear()


def test_api_accepts_jobs_while_redis_is_down(redis_down: None, session: Session) -> None:
    """Job submission only writes PostgreSQL (job + outbox row), so a broker outage does not
    reject work; health reports the degradation."""
    with TestClient(create_app()) as client:
        created = client.post(
            "/api/v1/jobs",
            json={"job_type": "report", "payload": {"report_type": "job_stats"}},
        )
        health = client.get("/api/v1/health")
    assert created.status_code == 202
    assert health.status_code == 503
    assert health.json()["checks"]["redis"]["status"] == "error"


def test_real_unreachable_broker_keeps_outbox_rows(app_db: str, session: Session) -> None:
    job_id = submit("report")
    dead_broker = Celery("dead", broker="redis://127.0.0.1:1/0")
    dead_broker.conf.update(
        broker_connection_timeout=0.5,
        task_publish_retry_policy={"max_retries": 0},
        broker_transport_options={"socket_connect_timeout": 0.5},
    )
    result = relay_outbox(get_sessionmaker(), CeleryPublisher(dead_broker), batch_size=10)
    assert (result.published, result.failed) == (0, 1)
    assert job_row(session, job_id)["status"] == "PENDING"
    # Once the broker is back the same row is published and the job runs.
    assert [r.outcome for r in Pipeline().run_until_settled()] == [Outcome.SUCCEEDED]


def test_api_returns_503_when_postgres_is_down(
    app_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/none")
    get_settings.cache_clear()
    from rescueai.db.session import dispose_engine

    dispose_engine()
    try:
        with TestClient(create_app()) as client:
            response = client.get("/api/v1/jobs")
    finally:
        dispose_engine()
        get_settings.cache_clear()
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    assert response.json()["error"]["code"] == "service_unavailable"


def test_worker_task_retries_the_message_when_postgres_is_unavailable(
    app_db: str, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from rescueai.worker import tasks

    job_id = submit("report")
    Pipeline().dispatch()
    calls: list[int] = []
    real_execute = JobExecutor.execute

    def flaky_db(self: JobExecutor, *args: Any) -> ExecutionResult:
        calls.append(1)
        if len(calls) <= 2:
            raise OperationalError("SELECT 1", {}, Exception("server closed the connection"))
        return real_execute(self, *args)

    monkeypatch.setattr(JobExecutor, "execute", flaky_db)
    monkeypatch.setattr(tasks, "DB_RETRY_COUNTDOWN_SECONDS", 0)
    result = tasks.execute_job.apply(kwargs={"job_id": str(job_id), "expected_attempt": 1})

    assert len(calls) == 3
    assert result.get()["outcome"] == "succeeded"
    assert job_row(session, job_id)["status"] == "SUCCEEDED"


def test_unknown_job_id_in_message_is_harmless(app_db: str) -> None:
    from rescueai.worker import tasks

    result = tasks.execute_job.apply(kwargs={"job_id": str(uuid.uuid4()), "expected_attempt": 1})
    assert result.get()["outcome"] == "skipped"
