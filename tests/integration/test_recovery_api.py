"""Manual recovery over HTTP: retry, cancel, recovery history, results, auth (real PostgreSQL)."""

import threading
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from rescueai.core.config import get_settings
from rescueai.main import create_app
from tests.integration.pipeline import Pipeline, actions, attempts, job_row, simulate, submit

pytestmark = pytest.mark.integration
KEY = "operator-key-0123456789abcdef"


def dead_letter_job(max_attempts: int = 2) -> uuid.UUID:
    job_id = submit("api_call", **simulate("fail_transient"), max_attempts=max_attempts)
    Pipeline().run_until_settled()
    return job_id


def test_manual_retry_requeues_with_extra_budget(
    app_db: str, api_client: TestClient, session: Session
) -> None:
    job_id = dead_letter_job()
    response = api_client.post(f"/api/v1/jobs/{job_id}/retry", json={"reason": "upstream fixed"})

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "PENDING"
    assert body["max_attempts"] == 2 + get_settings().manual_retry_extra_attempts
    assert body["completed_at"] is None
    assert actions(session, job_id)[-1] == "MANUAL_RETRY"

    Pipeline().run_until_settled()  # still failing upstream: uses the new budget, then stops
    job = job_row(session, job_id)
    assert job["status"] == "DEAD_LETTER"
    assert job["attempt_count"] == job["max_attempts"]


def test_retry_of_a_non_failed_job_is_409(app_db: str, api_client: TestClient) -> None:
    job_id = submit("report")
    response = api_client.post(f"/api/v1/jobs/{job_id}/retry")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"


def test_retry_unknown_job_is_404(app_db: str, api_client: TestClient) -> None:
    assert api_client.post(f"/api/v1/jobs/{uuid.uuid4()}/retry").status_code == 404


def test_concurrent_retry_requests_create_exactly_one_retry(
    app_db: str, api_client: TestClient, session: Session
) -> None:
    job_id = dead_letter_job()
    barrier = threading.Barrier(6)
    codes: list[int] = []

    def press_retry() -> None:
        barrier.wait()
        codes.append(api_client.post(f"/api/v1/jobs/{job_id}/retry").status_code)

    threads = [threading.Thread(target=press_retry) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(codes) == [202, 409, 409, 409, 409, 409]
    assert actions(session, job_id).count("MANUAL_RETRY") == 1
    session.rollback()
    from tests.integration.helpers import count

    # 1 original + 1 automatic retry + exactly one manual retry in the outbox.
    assert count(session, "outbox_events") == 3


def test_stale_retry_is_rejected(app_db: str, api_client: TestClient) -> None:
    job_id = dead_letter_job()
    response = api_client.post(f"/api/v1/jobs/{job_id}/retry", json={"expected_attempt_count": 1})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stale_state"
    ok = api_client.post(f"/api/v1/jobs/{job_id}/retry", json={"expected_attempt_count": 2})
    assert ok.status_code == 202


def test_hard_ceiling_of_ten_attempts(
    app_db: str, api_client: TestClient, session: Session
) -> None:
    job_id = submit("api_call", **simulate("fail_transient"), max_attempts=10)
    Pipeline().run_until_settled()
    assert job_row(session, job_id)["attempt_count"] == 10
    response = api_client.post(f"/api/v1/jobs/{job_id}/retry")
    assert response.status_code == 409
    assert "ceiling" in response.json()["error"]["message"]


def test_cancel_pending_job_is_immediate_and_idempotent(
    app_db: str, api_client: TestClient, session: Session
) -> None:
    job_id = submit("report")
    first = api_client.post(f"/api/v1/jobs/{job_id}/cancel", json={"reason": "not needed"})
    second = api_client.post(f"/api/v1/jobs/{job_id}/cancel")

    assert (first.status_code, first.json()["status"]) == (202, "CANCELLED")
    assert second.status_code == 200
    assert actions(session, job_id) == ["CANCELLED"]
    # The message that was already in the outbox is dropped by the worker.
    results = Pipeline().run_until_settled()
    assert results[0].outcome == "skipped"
    assert attempts(session, job_id) == []


def test_cancel_finished_job_is_409(app_db: str, api_client: TestClient) -> None:
    job_id = submit("report")
    Pipeline().run_until_settled()
    response = api_client.post(f"/api/v1/jobs/{job_id}/cancel")
    assert response.status_code == 409


def test_recovery_actions_and_result_endpoints(app_db: str, api_client: TestClient) -> None:
    job_id = submit("api_call", **simulate("flaky", failures_before_success=1))
    Pipeline().run_until_settled()

    history = api_client.get(f"/api/v1/jobs/{job_id}/recovery-actions").json()["items"]
    assert [a["action_type"] for a in history] == ["RETRY_SCHEDULED"]
    assert history[0]["actor_type"] == "SYSTEM"
    assert history[0]["details"]["error_type"] == "UpstreamTimeoutError"

    result = api_client.get(f"/api/v1/jobs/{job_id}/result")
    assert result.status_code == 200
    assert result.json()["result"]["simulated"] is True

    attempts_body = api_client.get(f"/api/v1/jobs/{job_id}/attempts").json()["items"]
    assert [a["status"] for a in attempts_body] == ["FAILED", "SUCCEEDED"]
    assert "stack_trace" not in attempts_body[0]


@pytest.fixture
def keyed_client(app_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("OPERATOR_API_KEYS", f"alice:{KEY}")
    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        yield client
    get_settings.cache_clear()


def test_authenticated_retry_is_audited_with_the_operator(
    keyed_client: TestClient, session: Session
) -> None:
    from sqlalchemy import text

    job_id = dead_letter_job()
    assert keyed_client.post(f"/api/v1/jobs/{job_id}/retry").status_code == 401
    response = keyed_client.post(f"/api/v1/jobs/{job_id}/retry", headers={"X-API-Key": KEY})
    assert response.status_code == 202

    session.rollback()
    actor = session.execute(
        text("SELECT actor_type, actor_id FROM recovery_actions WHERE action_type = 'MANUAL_RETRY'")
    ).one()
    assert tuple(actor) == ("USER", "alice")
    audit = session.execute(
        text("SELECT actor_id FROM audit_events WHERE action = 'job.retry_requested'")
    ).scalar_one()
    assert audit == "alice"
