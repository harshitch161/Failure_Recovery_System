"""Drives the real dispatcher + executor code synchronously against real PostgreSQL.

``InMemoryPublisher`` stands in for Redis only where a test wants to control delivery (drop,
duplicate, reorder messages). End-to-end tests with a real Redis broker and a real Celery worker
live in ``test_celery_e2e.py``.
"""

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import text
from sqlalchemy.orm import Session

from rescueai.core.config import Settings, get_settings
from rescueai.db.models import OutboxEvent
from rescueai.db.session import get_sessionmaker
from rescueai.repositories.outbox import EXECUTE_REQUESTED
from rescueai.schemas.job import JobCreate, JobCreateModel
from rescueai.services import job_service
from rescueai.services.dispatcher import promote_due_retries, relay_outbox
from rescueai.services.execution import ExecutionResult, JobExecutor

ADAPTER: TypeAdapter[JobCreateModel] = TypeAdapter(JobCreate)
FAR_FUTURE = timedelta(days=1)


def fast_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "retry_base_delay_seconds": 0.01,
        "retry_max_delay_seconds": 0.05,
        "task_soft_time_limit_seconds": 2,
        "task_hard_time_limit_seconds": 4,
        "heartbeat_interval_seconds": 0.2,
        "stale_running_after_seconds": 5,
        "ai_auto_analyze": False,
    }
    values.update(overrides)
    return get_settings().model_copy(update=values)


@dataclass
class InMemoryPublisher:
    messages: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    fail: bool = False

    def publish(self, event: OutboxEvent) -> None:
        if self.fail:
            raise ConnectionError("Error 111 connecting to redis:6379. Connection refused.")
        self.messages.append((event.event_type, dict(event.payload)))

    def take_executes(self) -> list[dict[str, Any]]:
        executes = [p for t, p in self.messages if t == EXECUTE_REQUESTED]
        self.messages = [(t, p) for t, p in self.messages if t != EXECUTE_REQUESTED]
        return executes


def submit(job_type: str = "etl", **payload_overrides: Any) -> uuid.UUID:
    payloads: dict[str, dict[str, Any]] = {
        "etl": {"source_dataset": "orders", "target_table": "dw_orders", "batch_size": 2000},
        "api_call": {"url": "https://api.example.com/v1/sync", "method": "POST"},
        "report": {"report_type": "job_stats", "period_days": 7},
    }
    payload = {**payloads[job_type], **payload_overrides}
    max_attempts = payload.pop("max_attempts", 3)
    request = ADAPTER.validate_python(
        {"job_type": job_type, "payload": payload, "max_attempts": max_attempts}
    )
    with get_sessionmaker()() as session:
        result = job_service.create_job(
            session, request, correlation_id="test-corr", default_max_attempts=3
        )
    return result.job.id


def simulate(outcome: str, **kw: Any) -> dict[str, Any]:
    return {"simulate": {"outcome": outcome, "duration_ms": kw.pop("duration_ms", 0), **kw}}


@dataclass
class Pipeline:
    settings: Settings = field(default_factory=fast_settings)
    publisher: InMemoryPublisher = field(default_factory=InMemoryPublisher)
    worker_id: str = "test-worker:1"
    executor_kwargs: dict[str, Any] = field(default_factory=dict)

    def executor(self, worker_id: str | None = None) -> JobExecutor:
        return JobExecutor(
            settings=self.settings,
            session_factory=get_sessionmaker(),
            worker_id=worker_id or self.worker_id,
            rng=lambda a, b: a,
            **self.executor_kwargs,
        )

    def dispatch(self) -> int:
        factory = get_sessionmaker()
        promote_due_retries(factory, limit=100, clock=lambda: datetime.now(UTC) + FAR_FUTURE)
        return relay_outbox(factory, self.publisher, batch_size=100).published

    def run_until_settled(self, max_rounds: int = 20) -> list[ExecutionResult]:
        """dispatch -> execute every published message -> repeat, until nothing moves."""
        results: list[ExecutionResult] = []
        for _ in range(max_rounds):
            self.dispatch()
            messages = self.publisher.take_executes()
            if not messages:
                return results
            for message in messages:
                results.append(
                    self.executor().execute(
                        uuid.UUID(message["job_id"]), message.get("expected_attempt")
                    )
                )
        raise AssertionError("pipeline did not settle")


def job_row(session: Session, job_id: uuid.UUID) -> dict[str, Any]:
    session.rollback()
    row = session.execute(text("SELECT * FROM jobs WHERE id = :i"), {"i": job_id}).mappings().one()
    return dict(row)


def attempts(session: Session, job_id: uuid.UUID) -> list[dict[str, Any]]:
    session.rollback()
    rows = session.execute(
        text("SELECT * FROM job_attempts WHERE job_id = :i ORDER BY attempt_number"), {"i": job_id}
    ).mappings()
    return [dict(r) for r in rows]


def actions(session: Session, job_id: uuid.UUID) -> list[str]:
    session.rollback()
    return list(
        session.execute(
            text(
                "SELECT action_type FROM recovery_actions WHERE job_id = :i ORDER BY created_at, id"
            ),
            {"i": job_id},
        ).scalars()
    )
