"""Metrics definitions verified against known data (real PostgreSQL)."""

import pytest
from fastapi.testclient import TestClient

from tests.integration.pipeline import Pipeline, simulate, submit

pytestmark = pytest.mark.integration


def test_metrics_summary_matches_the_definitions(app_db: str, api_client: TestClient) -> None:
    submit("report")  # succeeds first time: not a "job with failures"
    submit("api_call", **simulate("flaky", failures_before_success=1))  # auto-recovered
    dead = submit("api_call", **simulate("fail_transient"), max_attempts=2)  # dead-lettered
    submit("etl", **simulate("fail_permanent"))  # failed
    Pipeline().run_until_settled()
    in_flight = submit("report")  # still PENDING: excluded from recovery rate

    # Manual retry of the dead-lettered job, now healthy? It still fails (fail_transient).
    assert api_client.post(f"/api/v1/jobs/{dead}/retry").status_code == 202
    body = api_client.get("/api/v1/metrics/summary", params={"window_hours": 24}).json()

    assert body["jobs_total"] == 5
    assert body["jobs_by_status"]["SUCCEEDED"] == 2
    assert body["jobs_by_status"]["FAILED"] == 1
    assert body["jobs_by_status"]["PENDING"] == 2  # in_flight + the manually retried job
    assert body["attempts_total"] == 6  # 1 + 2 + 2 + 1
    assert body["retries"] == 2  # attempt_number > 1
    assert body["failed_attempts"] == 4
    # Final jobs with >=1 failed attempt: flaky (SUCCEEDED) + permanent (FAILED) = 2.
    assert body["jobs_with_failures"] == 2
    assert body["recovered"] == 1
    assert body["recovered_automatically"] == 1
    assert body["recovery_rate"] == 0.5
    errors = {e["error_type"]: e["count"] for e in body["failures_by_error_type"]}
    assert errors == {
        "UpstreamTimeoutError": 1,
        "UpstreamUnavailableError": 2,
        "InvalidJobInputError": 1,
    }
    assert body["durations"]["count"] == 2
    assert body["durations"]["p95_ms"] is not None
    assert body["outbox_unpublished"] == 2  # in_flight + the manual retry
    assert body["outbox_oldest_unpublished_age_seconds"] >= 0
    assert in_flight


def test_metrics_window_validation(app_db: str, api_client: TestClient) -> None:
    assert api_client.get("/api/v1/metrics/summary", params={"window_hours": 0}).status_code == 422
    empty = api_client.get("/api/v1/metrics/summary").json()
    assert empty["recovery_rate"] is None
    assert empty["jobs_total"] == 0
