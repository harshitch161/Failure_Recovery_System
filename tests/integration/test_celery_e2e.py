"""End to end through REAL Redis and a REAL Celery worker (no mocked queue).

dispatcher (relay) --Redis--> Celery worker (solo pool, in a thread) --> PostgreSQL.

Run integration tests against a dedicated Redis DB (e.g. REDIS_URL=redis://localhost:6379/15) so
a Compose worker on DB 0 cannot steal the test messages.
"""

import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from celery.contrib.testing.worker import start_worker
from redis import Redis
from sqlalchemy.orm import Session

from rescueai.core.config import get_settings
from rescueai.db.session import get_sessionmaker
from rescueai.services.dispatcher import promote_due_retries, relay_outbox
from rescueai.worker.celery_app import QUEUE_NAME, celery_app
from rescueai.worker.publisher import CeleryPublisher
from tests.integration.pipeline import attempts, job_row, simulate, submit

pytestmark = pytest.mark.integration


@pytest.fixture
def worker(app_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Fast retries for the test; the worker reads settings through get_settings().
    monkeypatch.setenv("RETRY_BASE_DELAY_SECONDS", "0.05")
    monkeypatch.setenv("RETRY_MAX_DELAY_SECONDS", "0.1")
    monkeypatch.setenv("AI_AUTO_ANALYZE", "false")
    get_settings.cache_clear()
    Redis.from_url(get_settings().broker_url).delete(QUEUE_NAME)  # start from an empty queue
    celery_app.loader.import_default_modules()
    with start_worker(celery_app, pool="solo", perform_ping_check=False, loglevel="WARNING"):
        yield
    get_settings.cache_clear()


def drive_until_final(session: Session, job_id: uuid.UUID, timeout: float = 30) -> str:
    publisher = CeleryPublisher(celery_app)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        factory = get_sessionmaker()
        promote_due_retries(factory, limit=100, clock=lambda: datetime.now(UTC) + timedelta(days=1))
        relay_outbox(factory, publisher, batch_size=100)
        status = str(job_row(session, job_id)["status"])
        if status in {"SUCCEEDED", "FAILED", "DEAD_LETTER", "CANCELLED"}:
            return status
        time.sleep(0.2)
    raise AssertionError(f"job did not finish; last status {job_row(session, job_id)['status']}")


def test_job_runs_through_real_redis_and_celery(worker: None, session: Session) -> None:
    job_id = submit("report")
    assert drive_until_final(session, job_id) == "SUCCEEDED"
    assert [a["status"] for a in attempts(session, job_id)] == ["SUCCEEDED"]


def test_transient_failure_is_retried_through_the_real_broker(
    worker: None, session: Session
) -> None:
    job_id = submit("api_call", **simulate("flaky", failures_before_success=2))
    assert drive_until_final(session, job_id) == "SUCCEEDED"
    assert [a["status"] for a in attempts(session, job_id)] == ["FAILED", "FAILED", "SUCCEEDED"]


def test_redelivered_message_is_dropped_by_the_real_worker(worker: None, session: Session) -> None:
    job_id = submit("report")
    assert drive_until_final(session, job_id) == "SUCCEEDED"
    # Simulate a broker redelivery of the same message.
    celery_app.send_task(
        "rescueai.execute_job", kwargs={"job_id": str(job_id), "expected_attempt": 1}
    )
    time.sleep(1.5)
    assert len(attempts(session, job_id)) == 1
