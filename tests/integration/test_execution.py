"""The execution + recovery engine against real PostgreSQL (Phase 3 acceptance criteria)."""

import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from rescueai.db.session import get_sessionmaker
from rescueai.jobs.errors import SimulatedCrash
from rescueai.services.dispatcher import sweep_stale_running
from rescueai.services.execution import Outcome
from tests.integration.helpers import count
from tests.integration.pipeline import (
    Pipeline,
    actions,
    attempts,
    fast_settings,
    job_row,
    simulate,
    submit,
)

pytestmark = pytest.mark.integration


def test_successful_job_reaches_succeeded_with_result(app_db: str, session: Session) -> None:
    job_id = submit("report")
    results = Pipeline().run_until_settled()

    assert [r.outcome for r in results] == [Outcome.SUCCEEDED]
    job = job_row(session, job_id)
    assert job["status"] == "SUCCEEDED"
    assert job["attempt_count"] == 1
    assert job["completed_at"] >= job["started_at"]
    assert job["locked_by"] is None
    history = attempts(session, job_id)
    assert [a["status"] for a in history] == ["SUCCEEDED"]
    assert history[0]["duration_ms"] >= 0
    assert count(session, "job_results") == 1


def test_transient_failure_is_retried_then_recovers(app_db: str, session: Session) -> None:
    job_id = submit("api_call", **simulate("flaky", failures_before_success=2))
    results = Pipeline().run_until_settled()

    assert [r.outcome for r in results] == [
        Outcome.RETRY_SCHEDULED, Outcome.RETRY_SCHEDULED, Outcome.SUCCEEDED,
    ]  # fmt: skip
    assert job_row(session, job_id)["status"] == "SUCCEEDED"
    history = attempts(session, job_id)
    assert [a["status"] for a in history] == ["FAILED", "FAILED", "SUCCEEDED"]
    assert all(a["retryable"] for a in history[:2])
    assert history[0]["error_type"] == "UpstreamTimeoutError"
    assert actions(session, job_id) == ["RETRY_SCHEDULED", "RETRY_SCHEDULED"]


def test_retry_waits_for_its_backoff(app_db: str, session: Session) -> None:
    """Without advancing the clock, a scheduled retry is NOT promoted early."""
    job_id = submit("api_call", **simulate("fail_transient"))
    pipeline = Pipeline(
        settings=fast_settings(retry_base_delay_seconds=600, retry_max_delay_seconds=600)
    )
    pipeline.dispatch()
    message = pipeline.publisher.take_executes()[0]
    pipeline.executor().execute(job_id, message["expected_attempt"])

    job = job_row(session, job_id)
    assert job["status"] == "RETRY_SCHEDULED"
    assert job["next_retry_at"] > datetime.now(UTC) + timedelta(seconds=250)  # 300..600s
    from rescueai.services.dispatcher import promote_due_retries

    assert promote_due_retries(get_sessionmaker(), limit=10) == 0  # not due yet


def test_permanent_failure_is_not_retried(app_db: str, session: Session) -> None:
    job_id = submit("etl", **simulate("fail_permanent"), max_attempts=5)
    results = Pipeline().run_until_settled()

    assert [r.outcome for r in results] == [Outcome.FAILED]
    job = job_row(session, job_id)
    assert (job["status"], job["attempt_count"]) == ("FAILED", 1)
    attempt = attempts(session, job_id)[0]
    assert attempt["retryable"] is False
    assert attempt["error_type"] == "InvalidJobInputError"
    assert "customer_id" in attempt["error_message"]
    assert actions(session, job_id) == ["MARKED_FAILED"]


def test_exhausted_retries_reach_dead_letter_with_full_history(
    app_db: str, session: Session
) -> None:
    job_id = submit("api_call", **simulate("fail_transient"), max_attempts=3)
    results = Pipeline().run_until_settled()

    assert [r.outcome for r in results][-1] == Outcome.DEAD_LETTER
    job = job_row(session, job_id)
    assert (job["status"], job["attempt_count"], job["max_attempts"]) == ("DEAD_LETTER", 3, 3)
    assert job["completed_at"] is not None
    assert len(attempts(session, job_id)) == 3  # nothing is lost
    assert actions(session, job_id) == ["RETRY_SCHEDULED", "RETRY_SCHEDULED", "DEAD_LETTERED"]


def test_timeout_is_recorded_as_timed_out_and_retried(app_db: str, session: Session) -> None:
    job_id = submit("report", **simulate("timeout"), max_attempts=2)
    pipeline = Pipeline(settings=fast_settings(task_soft_time_limit_seconds=1))
    results = pipeline.run_until_settled()

    assert [r.outcome for r in results] == [Outcome.RETRY_SCHEDULED, Outcome.DEAD_LETTER]
    assert [a["status"] for a in attempts(session, job_id)] == ["TIMED_OUT", "TIMED_OUT"]
    assert attempts(session, job_id)[0]["duration_ms"] >= 900


def test_duplicate_delivery_executes_once(app_db: str, session: Session) -> None:
    job_id = submit("report")
    pipeline = Pipeline()
    pipeline.dispatch()
    message = pipeline.publisher.take_executes()[0]

    first = pipeline.executor().execute(job_id, message["expected_attempt"])
    second = pipeline.executor("other-worker:2").execute(job_id, message["expected_attempt"])

    assert (first.outcome, second.outcome) == (Outcome.SUCCEEDED, Outcome.SKIPPED)
    assert len(attempts(session, job_id)) == 1
    assert count(session, "job_results") == 1


def test_concurrent_duplicate_deliveries_claim_once(app_db: str, session: Session) -> None:
    job_id = submit("report", **simulate("succeed", duration_ms=300))
    pipeline = Pipeline()
    pipeline.dispatch()
    message = pipeline.publisher.take_executes()[0]
    outcomes: list[Outcome] = []
    barrier = threading.Barrier(4)

    def deliver(n: int) -> None:
        barrier.wait()
        outcomes.append(
            pipeline.executor(f"w:{n}").execute(job_id, message["expected_attempt"]).outcome
        )

    threads = [threading.Thread(target=deliver, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == sorted([Outcome.SUCCEEDED] + [Outcome.SKIPPED] * 3)
    assert len(attempts(session, job_id)) == 1


def test_stale_message_from_an_earlier_cycle_is_dropped(app_db: str, session: Session) -> None:
    job_id = submit("api_call", **simulate("flaky", failures_before_success=1))
    pipeline = Pipeline()
    pipeline.dispatch()
    first_message = pipeline.publisher.take_executes()[0]
    pipeline.executor().execute(job_id, first_message["expected_attempt"])  # fails, retry later
    pipeline.dispatch()  # retry promoted + published (expected_attempt=2)

    # The original message is redelivered late (e.g. Redis visibility timeout).
    late = pipeline.executor().execute(job_id, first_message["expected_attempt"])
    assert late.outcome == Outcome.SKIPPED
    assert "stale" in late.detail
    results = pipeline.run_until_settled()
    assert [r.outcome for r in results] == [Outcome.SUCCEEDED]
    assert len(attempts(session, job_id)) == 2


def test_worker_crash_is_recovered_by_the_sweeper(app_db: str, session: Session) -> None:
    job_id = submit("etl", **simulate("crash", failures_before_success=1))

    def crash() -> None:
        raise SimulatedCrash

    pipeline = Pipeline(executor_kwargs={"crash": crash})
    pipeline.dispatch()
    message = pipeline.publisher.take_executes()[0]
    with pytest.raises(SimulatedCrash):
        pipeline.executor().execute(job_id, message["expected_attempt"])

    # The worker "died": job and attempt are stuck RUNNING, heartbeat stops.
    assert job_row(session, job_id)["status"] == "RUNNING"
    settings = pipeline.settings
    assert sweep_stale_running(get_sessionmaker(), settings) == 0  # heartbeat still fresh
    later = lambda: datetime.now(UTC) + timedelta(seconds=settings.stale_running_after_seconds + 1)  # noqa: E731
    assert sweep_stale_running(get_sessionmaker(), settings, clock=later, rng=lambda a, b: a) == 1

    history = attempts(session, job_id)
    assert history[0]["status"] == "INTERRUPTED"
    assert history[0]["error_type"] == "WorkerLost"
    assert job_row(session, job_id)["status"] == "RETRY_SCHEDULED"
    assert actions(session, job_id) == ["INTERRUPTED_RECOVERED"]

    results = pipeline.run_until_settled()
    assert [r.outcome for r in results] == [Outcome.SUCCEEDED]


def test_etl_resume_after_crash_does_not_duplicate_batches(app_db: str, session: Session) -> None:
    """The crash happens after half the batches were committed; the retry loads the rest."""
    job_id = submit("etl", **simulate("crash", failures_before_success=1))

    def crash() -> None:
        raise SimulatedCrash

    pipeline = Pipeline(executor_kwargs={"crash": crash})
    pipeline.dispatch()
    message = pipeline.publisher.take_executes()[0]
    with pytest.raises(SimulatedCrash):
        pipeline.executor().execute(job_id, message["expected_attempt"])
    loaded_before_crash = count(session, "etl_batches")
    assert loaded_before_crash > 0

    later = lambda: datetime.now(UTC) + timedelta(hours=1)  # noqa: E731
    sweep_stale_running(get_sessionmaker(), pipeline.settings, clock=later)
    pipeline.run_until_settled()

    session.rollback()
    result = session.execute(
        text("SELECT result FROM job_results WHERE job_id = :i"), {"i": job_id}
    ).scalar_one()
    assert result["batches_already_loaded"] == loaded_before_crash
    assert count(session, "etl_batches") == result["batches"]  # each batch exactly once
    by_attempt: dict[int, int] = dict(
        session.execute(  # type: ignore[arg-type]
            text("SELECT attempt_number, count(*) FROM etl_batches GROUP BY attempt_number")
        ).all()
    )
    assert by_attempt[1] == loaded_before_crash


def test_job_that_always_crashes_is_dead_lettered(app_db: str, session: Session) -> None:
    job_id = submit("report", **simulate("crash", failures_before_success=9), max_attempts=2)

    def crash() -> None:
        raise SimulatedCrash

    pipeline = Pipeline(executor_kwargs={"crash": crash})
    later = lambda: datetime.now(UTC) + timedelta(hours=1)  # noqa: E731
    for _ in range(2):
        pipeline.dispatch()
        message = pipeline.publisher.take_executes()[0]
        with pytest.raises(SimulatedCrash):
            pipeline.executor().execute(job_id, message["expected_attempt"])
        sweep_stale_running(get_sessionmaker(), pipeline.settings, clock=later)
    assert job_row(session, job_id)["status"] == "DEAD_LETTER"
    assert [a["status"] for a in attempts(session, job_id)] == ["INTERRUPTED", "INTERRUPTED"]


def test_cancelling_a_running_job_stops_it_at_a_checkpoint(app_db: str, session: Session) -> None:
    from rescueai.db.enums import ActorType
    from rescueai.services import job_service
    from rescueai.services.job_service import Actor

    job_id = submit("report", **simulate("succeed", duration_ms=5000))
    pipeline = Pipeline()
    pipeline.dispatch()
    message = pipeline.publisher.take_executes()[0]
    outcome: list[Outcome] = []
    worker = threading.Thread(
        target=lambda: outcome.append(
            pipeline.executor().execute(job_id, message["expected_attempt"]).outcome
        )
    )
    worker.start()
    for _ in range(50):
        if job_row(session, job_id)["status"] == "RUNNING":
            break
        threading.Event().wait(0.05)
    with get_sessionmaker()() as s:
        result = job_service.cancel_job(
            s, job_id, reason="test", actor=Actor(ActorType.ANONYMOUS), correlation_id=None
        )
    assert result.job.cancel_requested is True
    worker.join(timeout=10)

    assert outcome == [Outcome.CANCELLED]
    assert job_row(session, job_id)["status"] == "CANCELLED"
    assert attempts(session, job_id)[0]["status"] == "INTERRUPTED"
    assert actions(session, job_id) == ["CANCEL_REQUESTED", "CANCELLED"]


def test_lost_ownership_discards_the_late_result(app_db: str, session: Session) -> None:
    """A worker that was presumed dead (but was only slow) must not overwrite the recovery."""
    job_id = submit("report", **simulate("succeed", duration_ms=1500))
    settings = fast_settings(heartbeat_interval_seconds=30, stale_running_after_seconds=61)
    pipeline = Pipeline(settings=settings)
    pipeline.dispatch()
    message = pipeline.publisher.take_executes()[0]
    outcome: list[Outcome] = []
    worker = threading.Thread(
        target=lambda: outcome.append(
            pipeline.executor().execute(job_id, message["expected_attempt"]).outcome
        )
    )
    worker.start()
    for _ in range(50):
        if job_row(session, job_id)["status"] == "RUNNING":
            break
        threading.Event().wait(0.05)
    later = lambda: datetime.now(UTC) + timedelta(hours=1)  # noqa: E731
    assert sweep_stale_running(get_sessionmaker(), settings, clock=later) == 1
    worker.join(timeout=10)

    assert outcome == [Outcome.LOST_OWNERSHIP]
    assert job_row(session, job_id)["status"] == "RETRY_SCHEDULED"
    assert count(session, "job_results") == 0


def test_finish_transaction_failure_leaves_consistent_state(
    app_db: str, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the finishing transaction fails midway, NOTHING of it is committed: the job and attempt
    stay RUNNING (no half-written success), and the sweeper later recovers them."""
    from rescueai.repositories.recovery import ResultRepository

    job_id = submit("report")
    pipeline = Pipeline()
    pipeline.dispatch()
    message = pipeline.publisher.take_executes()[0]

    def boom(*_a: object, **_k: object) -> bool:
        raise RuntimeError("disk full while writing the result")

    monkeypatch.setattr(ResultRepository, "insert_if_absent", boom)
    with pytest.raises(RuntimeError):
        pipeline.executor().execute(job_id, message["expected_attempt"])
    monkeypatch.undo()

    assert job_row(session, job_id)["status"] == "RUNNING"
    assert attempts(session, job_id)[0]["status"] == "RUNNING"
    assert count(session, "job_results") == 0
    later = lambda: datetime.now(UTC) + timedelta(hours=1)  # noqa: E731
    sweep_stale_running(get_sessionmaker(), pipeline.settings, clock=later)
    assert [r.outcome for r in pipeline.run_until_settled()] == [Outcome.SUCCEEDED]


def test_unknown_job_message_is_skipped(app_db: str) -> None:
    assert Pipeline().executor().execute(uuid.uuid4(), 1).outcome == Outcome.SKIPPED


def test_crash_simulation_can_be_disabled(app_db: str, session: Session) -> None:
    job_id = submit("report", **simulate("crash", failures_before_success=1))
    Pipeline(settings=fast_settings(simulation_allow_crash=False)).run_until_settled()
    assert job_row(session, job_id)["status"] == "FAILED"
    assert attempts(session, job_id)[0]["error_type"] == "JobConfigurationError"
