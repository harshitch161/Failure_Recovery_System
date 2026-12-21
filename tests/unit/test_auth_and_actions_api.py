"""Privileged endpoints: authentication, status codes and error mapping (services stubbed)."""

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rescueai.core.config import get_settings
from rescueai.core.errors import InvalidStateError, StaleStateError
from rescueai.db.enums import ActorType, JobStatus
from rescueai.services import job_service
from rescueai.services.job_service import Actor, AnalysisRequestResult, CancelResult
from tests.unit.test_jobs_api import make_job

KEY = "alice-key-0123456789abcdef"
JOB_ID = uuid.uuid4()


@pytest.fixture
def with_keys(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("OPERATOR_API_KEYS", f"alice:{KEY},bot:other-key-0123456789")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    seen: dict[str, Any] = {}

    def retry(_s: Any, job_id: uuid.UUID, command: Any, *, actor: Actor, **kw: Any) -> Any:
        seen.update(job_id=job_id, command=command, actor=actor, **kw)
        return make_job(id=job_id, status=JobStatus.PENDING)

    monkeypatch.setattr(job_service, "retry_job", retry)
    return seen


def test_open_in_test_environment_without_keys(
    client: TestClient, captured: dict[str, Any]
) -> None:
    response = client.post(f"/api/v1/jobs/{JOB_ID}/retry")
    assert response.status_code == 202
    assert captured["actor"] == Actor(ActorType.ANONYMOUS)


def test_missing_key_is_401_with_challenge(
    with_keys: None, client: TestClient, captured: dict[str, Any]
) -> None:
    response = client.post(f"/api/v1/jobs/{JOB_ID}/retry")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "ApiKey"
    assert response.json()["error"]["code"] == "unauthorized"
    assert captured == {}  # the service was never reached


def test_wrong_key_is_401(with_keys: None, client: TestClient, captured: dict[str, Any]) -> None:
    response = client.post(f"/api/v1/jobs/{JOB_ID}/retry", headers={"X-API-Key": "nope" * 5})
    assert response.status_code == 401
    assert captured == {}


def test_valid_key_identifies_the_actor(
    with_keys: None, client: TestClient, captured: dict[str, Any]
) -> None:
    response = client.post(
        f"/api/v1/jobs/{JOB_ID}/retry",
        headers={"X-API-Key": KEY},
        json={"reason": "upstream fixed", "expected_attempt_count": 3},
    )
    assert response.status_code == 202
    assert captured["actor"] == Actor(ActorType.USER, "alice")
    assert captured["command"].expected_attempt_count == 3
    assert captured["command"].reason == "upstream fixed"


def test_production_without_keys_refuses(
    monkeypatch: pytest.MonkeyPatch, client: TestClient, captured: dict[str, Any]
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    get_settings.cache_clear()
    try:
        response = client.post(f"/api/v1/jobs/{JOB_ID}/retry")
    finally:
        get_settings.cache_clear()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_not_configured"


def test_reads_stay_public(
    with_keys: None, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(job_service, "get_job", lambda *_a: make_job(id=JOB_ID))
    assert client.get(f"/api/v1/jobs/{JOB_ID}").status_code == 200


def test_whoami(with_keys: None, client: TestClient) -> None:
    body = client.get("/api/v1/auth/whoami", headers={"X-API-Key": KEY}).json()
    assert body == {
        "auth_required": True,
        "authenticated": True,
        "actor_type": "USER",
        "actor_id": "alice",
    }
    assert client.get("/api/v1/auth/whoami", headers={"X-API-Key": "bad" * 6}).status_code == 401
    anonymous = client.get("/api/v1/auth/whoami").json()
    assert anonymous == {
        "auth_required": True,
        "authenticated": False,
        "actor_type": "ANONYMOUS",
        "actor_id": None,
    }


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (InvalidStateError("nope"), "invalid_state"),
        (StaleStateError("changed"), "stale_state"),
    ],
)
def test_retry_conflicts_are_409(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, error: Exception, code: str
) -> None:
    def fail(*_a: Any, **_k: Any) -> Any:
        raise error

    monkeypatch.setattr(job_service, "retry_job", fail)
    response = client.post(f"/api/v1/jobs/{JOB_ID}/retry")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == code


def test_retry_body_is_validated(client: TestClient) -> None:
    assert client.post(f"/api/v1/jobs/{JOB_ID}/retry", json={"bogus": 1}).status_code == 422
    assert (
        client.post(f"/api/v1/jobs/{JOB_ID}/retry", json={"expected_attempt_count": 11}).status_code
        == 422
    )


def test_cancel_repeat_returns_200(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    job = make_job(id=JOB_ID, status=JobStatus.CANCELLED)
    monkeypatch.setattr(job_service, "cancel_job", lambda *a, **k: CancelResult(job, changed=False))
    assert client.post(f"/api/v1/jobs/{JOB_ID}/cancel").status_code == 200
    monkeypatch.setattr(job_service, "cancel_job", lambda *a, **k: CancelResult(job, changed=True))
    assert client.post(f"/api/v1/jobs/{JOB_ID}/cancel").status_code == 202


def test_analyze_returns_202(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        job_service,
        "request_analysis",
        lambda *a, **k: AnalysisRequestResult(make_job(id=JOB_ID), deduplicated=True),
    )
    response = client.post(f"/api/v1/jobs/{JOB_ID}/analyze")
    assert response.status_code == 202
    assert response.json()["deduplicated"] is True
    assert response.json()["status"] == "queued"


def test_oversized_body_is_413(client: TestClient) -> None:
    response = client.post(
        "/api/v1/jobs",
        content=b'{"job_type": "etl", "x": "' + b"a" * 70_000 + b'"}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert response.headers["x-correlation-id"]


def test_malformed_operator_keys_fail_settings_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    from rescueai.core.config import Settings

    monkeypatch.setenv("OPERATOR_API_KEYS", "alice:short")
    with pytest.raises(ValidationError, match="OPERATOR_API_KEYS"):
        Settings()
