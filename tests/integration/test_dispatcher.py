"""Transactional outbox relay, retry promotion and stale-QUEUED re-dispatch (real PostgreSQL)."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from rescueai.db.session import get_sessionmaker
from rescueai.services.dispatcher import relay_outbox, sweep_stale_queued
from rescueai.services.execution import Outcome
from tests.integration.pipeline import InMemoryPublisher, Pipeline, actions, job_row, submit

pytestmark = pytest.mark.integration


def outbox(session: Session) -> list[dict[str, object]]:
    session.rollback()
    return [
        dict(r)
        for r in session.execute(text("SELECT * FROM outbox_events ORDER BY created_at")).mappings()
    ]


def test_relay_publishes_and_marks_job_queued(app_db: str, session: Session) -> None:
    job_id = submit("report")
    publisher = InMemoryPublisher()
    result = relay_outbox(get_sessionmaker(), publisher, batch_size=10)

    assert (result.published, result.failed) == (1, 0)
    assert publisher.messages == [
        ("job.execute_requested", {"job_id": str(job_id), "expected_attempt": 1})
    ]
    event = outbox(session)[0]
    assert event["published_at"] is not None
    assert event["publish_attempts"] == 1
    assert job_row(session, job_id)["status"] == "QUEUED"
    # A second run publishes nothing new.
    assert relay_outbox(get_sessionmaker(), publisher, batch_size=10).published == 0


def test_broker_outage_keeps_events_for_later(app_db: str, session: Session) -> None:
    """DB commit succeeded, Redis publish failed: the job is not lost, it waits in the outbox."""
    job_id = submit("report")
    publisher = InMemoryPublisher(fail=True)
    for _ in range(3):
        assert relay_outbox(get_sessionmaker(), publisher, batch_size=10).failed == 1

    event = outbox(session)[0]
    assert event["published_at"] is None
    assert event["publish_attempts"] == 3
    assert "Connection refused" in str(event["last_error"])
    assert job_row(session, job_id)["status"] == "PENDING"

    publisher.fail = False  # Redis is back
    results = Pipeline(publisher=publisher).run_until_settled()
    assert [r.outcome for r in results] == [Outcome.SUCCEEDED]
    assert outbox(session)[0]["last_error"] is None


def test_relay_crash_after_publish_causes_only_a_harmless_duplicate(
    app_db: str, session: Session
) -> None:
    """Publish succeeded, but the relay died before committing published_at: the event is
    published again, and the executor drops the duplicate."""
    job_id = submit("report")
    publisher = InMemoryPublisher()

    class CrashAfterPublish(Exception):
        pass

    class Flaky:
        def publish(self, event: object) -> None:
            publisher.publish(event)  # type: ignore[arg-type]
            raise CrashAfterPublish

    # The failure happens after the message left; the transaction marks it failed, not published.
    relay_outbox(get_sessionmaker(), Flaky(), batch_size=10)
    relay_outbox(get_sessionmaker(), publisher, batch_size=10)
    executes = publisher.take_executes()
    assert len(executes) == 2  # duplicate delivery

    pipeline = Pipeline(publisher=publisher)
    outcomes = [
        pipeline.executor().execute(job_id, m["expected_attempt"]).outcome for m in executes
    ]
    assert outcomes == [Outcome.SUCCEEDED, Outcome.SKIPPED]


def test_concurrent_relays_never_publish_the_same_event_twice(app_db: str) -> None:
    for _ in range(30):
        submit("report")
    publishers = [InMemoryPublisher() for _ in range(3)]
    barrier = threading.Barrier(3)

    def run(p: InMemoryPublisher) -> None:
        barrier.wait()
        while relay_outbox(get_sessionmaker(), p, batch_size=4).published:
            pass

    threads = [threading.Thread(target=run, args=(p,)) for p in publishers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    published = [m[1]["job_id"] for p in publishers for m in p.messages]
    assert len(published) == 30
    assert len(set(published)) == 30  # SKIP LOCKED: no overlap between relays


def test_lost_broker_message_is_redispatched(app_db: str, session: Session) -> None:
    job_id = submit("report")
    pipeline = Pipeline()
    pipeline.dispatch()
    pipeline.publisher.take_executes()  # the message vanishes (e.g. Redis flushed)
    assert job_row(session, job_id)["status"] == "QUEUED"

    settings = pipeline.settings
    assert sweep_stale_queued(get_sessionmaker(), settings) == 0  # not stale yet
    later = lambda: datetime.now(UTC) + timedelta(seconds=settings.stale_queued_after_seconds + 5)  # noqa: E731
    assert sweep_stale_queued(get_sessionmaker(), settings, clock=later) == 1
    assert job_row(session, job_id)["status"] == "PENDING"
    assert actions(session, job_id) == ["REDISPATCHED"]

    results = pipeline.run_until_settled()
    assert [r.outcome for r in results] == [Outcome.SUCCEEDED]


def test_unknown_event_type_is_kept_with_error(app_db: str, session: Session) -> None:
    from rescueai.worker.celery_app import celery_app
    from rescueai.worker.publisher import CeleryPublisher
    from tests.integration.helpers import insert_outbox_event

    insert_outbox_event(session, event_type="job.unknown")
    session.commit()
    result = relay_outbox(get_sessionmaker(), CeleryPublisher(celery_app), batch_size=10)
    assert result.failed == 1
    assert "no task" in str(outbox(session)[0]["last_error"])
