"""AI module: output validation, safety policy, context sanitization, SDK error mapping, guard."""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import fakeredis
import httpx
import pytest
from pydantic import ValidationError

from rescueai.ai.client import LLMFailure, OpenAIClient
from rescueai.ai.context import build_context
from rescueai.ai.fallback import fallback_diagnosis
from rescueai.ai.guard import AIGuard
from rescueai.ai.policy import enforce_safety
from rescueai.ai.schemas import DIAGNOSIS_JSON_SCHEMA, Diagnosis
from rescueai.db.enums import (
    AttemptStatus,
    FailureCategory,
    JobStatus,
    JobType,
    RecommendedAction,
)
from rescueai.db.models import Job, JobAttempt

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def valid_output(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "category": "network_timeout",
        "probable_root_cause": "inventory-api timed out on every attempt.",
        "evidence": ["3 attempts failed with UpstreamTimeoutError"],
        "recommended_action": "retry_later",
        "action_explanation": "Transient upstream latency; retry after it recovers.",
        "confidence": 0.82,
        "requires_human_approval": False,
    }
    data.update(overrides)
    return data


def make_job(**overrides: Any) -> Job:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "job_type": JobType.API_CALL,
        "payload": {
            "url": "https://api.example.com/v1/orders?token=SECRET-QUERY",
            "method": "POST",
            "timeout_seconds": 5.0,
        },
        "status": JobStatus.DEAD_LETTER,
        "attempt_count": 3,
        "max_attempts": 3,
        "cancel_requested": False,
        "idempotency_key": "customer-42-order",
        "correlation_id": "corr-secret",
    }
    values.update(overrides)
    return Job(**values)


def make_attempt(n: int, **overrides: Any) -> JobAttempt:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "attempt_number": n,
        "status": AttemptStatus.FAILED,
        "error_type": "UpstreamTimeoutError",
        "error_message": "timeout calling https://bob:pw123@api.example.com",
        "stack_trace": "Traceback...\nUpstreamTimeoutError: boom",
        "retryable": True,
        "worker_id": "worker-host-9",
        "duration_ms": 5000,
        "started_at": NOW,
    }
    values.update(overrides)
    return JobAttempt(**values)


# ------------------------------------------------------------------ output validation
def test_valid_output_parses() -> None:
    d = Diagnosis.model_validate_json(json.dumps(valid_output()))
    assert d.category == FailureCategory.NETWORK_TIMEOUT
    assert d.recommended_action == RecommendedAction.RETRY_LATER


@pytest.mark.parametrize(
    "bad",
    [
        "not json at all",
        '{"category": "network_timeout"}',  # missing fields
        json.dumps(valid_output(category="drop_tables")),  # outside the closed vocabulary
        json.dumps(valid_output(recommended_action="run_shell_command")),
        json.dumps(valid_output(confidence=1.7)),
        json.dumps(valid_output(confidence=-0.1)),
        json.dumps(valid_output(evidence=[])),
        json.dumps(valid_output(evidence=["x"] * 9)),
        json.dumps(valid_output(probable_root_cause="x" * 1001)),
        json.dumps(valid_output(execute="rm -rf /")),  # extra field
        json.dumps(valid_output(sql="DROP TABLE jobs;")),
    ],
)
def test_invalid_or_malicious_output_is_rejected(bad: str) -> None:
    with pytest.raises(ValidationError):
        Diagnosis.model_validate_json(bad)


def test_text_fields_are_sanitized_even_if_valid() -> None:
    d = Diagnosis.model_validate(
        valid_output(
            probable_root_cause="Leaked key sk-proj-ABCDEFGHIJKLMNOPQRST1234 in\x1b logs",
            evidence=["password=hunter2 appeared"],
        )
    )
    assert "sk-proj" not in d.probable_root_cause
    assert "\x1b" not in d.probable_root_cause
    assert "hunter2" not in d.evidence[0]


def test_json_schema_is_strict_mode_compatible() -> None:
    schema = DIAGNOSIS_JSON_SCHEMA
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])  # type: ignore[call-overload]


# ------------------------------------------------------------------ safety policy
def test_model_cannot_relax_approval_for_risky_actions() -> None:
    d = Diagnosis.model_validate(valid_output(recommended_action="fix_configuration"))
    assert enforce_safety(d, last_error_retryable=True).requires_human_approval is True


def test_low_confidence_requires_approval() -> None:
    d = Diagnosis.model_validate(valid_output(confidence=0.3))
    assert enforce_safety(d, last_error_retryable=True).requires_human_approval is True


def test_disagreement_with_deterministic_engine_requires_approval() -> None:
    d = Diagnosis.model_validate(valid_output(recommended_action="retry", confidence=0.99))
    assert enforce_safety(d, last_error_retryable=False).requires_human_approval is True


def test_safe_confident_recommendation_needs_no_approval() -> None:
    d = Diagnosis.model_validate(valid_output())
    assert enforce_safety(d, last_error_retryable=True).requires_human_approval is False


def test_model_can_always_ask_for_more_review() -> None:
    d = Diagnosis.model_validate(valid_output(requires_human_approval=True))
    assert enforce_safety(d, last_error_retryable=True).requires_human_approval is True


# ------------------------------------------------------------------ context
def test_context_contains_no_sensitive_values() -> None:
    job = make_job()
    ctx = build_context(job, [make_attempt(1), make_attempt(2)], [], max_chars=12000)
    for secret in ("SECRET-QUERY", "pw123", "customer-42-order", "corr-secret", "worker-host-9"):
        assert secret not in ctx.text
    doc = json.loads(ctx.text)
    assert doc["job"]["payload"]["url_host"] == "api.example.com"
    assert doc["job"]["payload"]["method"] == "POST"
    assert len(doc["attempts"]) == 2
    assert ctx.last_error_retryable is True


def test_context_respects_the_size_budget() -> None:
    attempts = [
        make_attempt(i, error_message="e" * 4000, stack_trace="t" * 20000) for i in range(1, 11)
    ]
    ctx = build_context(make_job(attempt_count=10, max_attempts=10), attempts, [], max_chars=2000)
    assert len(ctx.text) <= 2000


# ------------------------------------------------------------------ fallback
def test_fallback_maps_known_error_types() -> None:
    d = fallback_diagnosis(make_job(), [make_attempt(1), make_attempt(2), make_attempt(3)])
    assert d.category == FailureCategory.NETWORK_TIMEOUT
    assert d.recommended_action == RecommendedAction.RETRY_LATER
    assert any("3 of 3" in e for e in d.evidence)


def test_fallback_escalates_unknown_errors() -> None:
    d = fallback_diagnosis(make_job(), [make_attempt(1, error_type="WeirdBug", retryable=False)])
    assert d.category == FailureCategory.UNKNOWN
    assert d.recommended_action == RecommendedAction.ESCALATE_TO_HUMAN
    assert enforce_safety(d, last_error_retryable=False).requires_human_approval is True


def test_fallback_for_invalid_input() -> None:
    d = fallback_diagnosis(
        make_job(status=JobStatus.FAILED),
        [make_attempt(1, error_type="InvalidJobInputError", retryable=False)],
    )
    assert d.recommended_action == RecommendedAction.FIX_INPUT_AND_RESUBMIT


# ------------------------------------------------------------------ OpenAI client (real SDK)
def _client(handler: Any) -> OpenAIClient:
    return OpenAIClient(
        api_key="sk-test-0000000000000000",
        model="gpt-test",
        timeout_seconds=2,
        max_output_tokens=500,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def _response_body(text: str, status: str = "completed") -> dict[str, Any]:
    return {
        "id": "resp_1",
        "object": "response",
        "created_at": 1,
        "model": "gpt-test-2026",
        "status": status,
        "output": [
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": 120,
            "output_tokens": 40,
            "total_tokens": 160,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        },
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }


def test_openai_success_returns_text_and_usage() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=_response_body(json.dumps(valid_output())))

    response = _client(handler).diagnose(instructions="sys", context='{"job": {}}')
    assert Diagnosis.model_validate_json(response.text).category == FailureCategory.NETWORK_TIMEOUT
    assert (response.model, response.input_tokens, response.output_tokens) == (
        "gpt-test-2026",
        120,
        40,
    )
    assert seen["store"] is False
    assert seen["text"]["format"]["strict"] is True
    assert seen["max_output_tokens"] == 500


@pytest.mark.parametrize(
    ("status_code", "reason", "trips"),
    [(429, "rate_limited", True), (500, "service_error", True), (401, "auth_error", True),
     (400, "bad_request", False)],
)  # fmt: skip
def test_openai_http_errors_map_to_reasons(status_code: int, reason: str, trips: bool) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code, json={"error": {"message": "x", "type": "e"}}, headers={"retry-after": "0"}
        )

    with pytest.raises(LLMFailure) as excinfo:
        _client(handler).diagnose(instructions="sys", context="{}")
    assert excinfo.value.reason == reason
    assert excinfo.value.trips_breaker is trips


def test_openai_timeout_maps_to_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(LLMFailure) as excinfo:
        _client(handler).diagnose(instructions="sys", context="{}")
    assert excinfo.value.reason == "timeout"


def test_openai_incomplete_output_is_rejected() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_response_body('{"category": "net', status="incomplete"))

    with pytest.raises(LLMFailure) as excinfo:
        _client(handler).diagnose(instructions="sys", context="{}")
    assert excinfo.value.reason == "output_truncated"


# ------------------------------------------------------------------ guard
def _guard(budget: int = 1000, threshold: int = 3) -> AIGuard:
    return AIGuard(
        fakeredis.FakeRedis(),
        daily_token_budget=budget,
        failure_threshold=threshold,
        open_seconds=60,
    )


def test_budget_blocks_after_exhaustion() -> None:
    guard = _guard(budget=100)
    assert guard.blocked_reason() is None
    guard.record_usage(150)
    assert guard.blocked_reason() == "budget_exhausted"


def test_zero_budget_means_unlimited() -> None:
    guard = _guard(budget=0)
    guard.record_usage(10**9)
    assert guard.blocked_reason() is None


def test_circuit_opens_after_threshold_and_success_resets_streak() -> None:
    guard = _guard(threshold=3)
    guard.record_failure()
    guard.record_failure()
    guard.record_usage(1)  # success resets the streak
    guard.record_failure()
    guard.record_failure()
    assert guard.blocked_reason() is None
    guard.record_failure()
    assert guard.blocked_reason() == "circuit_open"


def test_guard_fails_closed_when_redis_is_down() -> None:
    import redis

    broken = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2)
    guard = AIGuard(broken, daily_token_budget=10, failure_threshold=3, open_seconds=60)
    assert guard.blocked_reason() == "guard_unavailable"
    guard.record_failure()  # must not raise
    guard.record_usage(5)
