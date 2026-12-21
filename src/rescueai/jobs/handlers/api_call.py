"""``api_call``: call an external HTTP API.

Real network calls happen ONLY for hosts in API_CALL_ALLOWED_HOSTS (an SSRF guard: user-supplied
URLs must never reach internal services or cloud metadata endpoints). Other hosts are simulated.
An ``Idempotency-Key`` header (the job id) lets a well-behaved upstream deduplicate the request
when an attempt is repeated after a crash: the one side effect we cannot roll back ourselves.
"""

import hashlib
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from rescueai.jobs.context import JobContext
from rescueai.jobs.errors import (
    RateLimitedError,
    UpstreamRejectedError,
    UpstreamTimeoutError,
    UpstreamUnavailableError,
)
from rescueai.jobs.simulation import simulate_work, spec_of
from rescueai.schemas.job_payloads import ApiCallPayload


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return float(response.headers.get("Retry-After", ""))
    except ValueError:
        return None


def run(ctx: JobContext) -> dict[str, Any]:
    payload = ApiCallPayload.model_validate(ctx.payload)
    host = (urlsplit(payload.url).hostname or "").lower()
    allowed = {h.lower() for h in ctx.settings.api_call_allowed_hosts}
    spec = spec_of(ctx.payload)

    if host not in allowed or spec is not None:
        simulate_work(ctx, spec)
        digest = hashlib.sha256(f"{ctx.job_id}{payload.url}".encode()).hexdigest()
        return {"simulated": True, "status_code": 200, "method": payload.method,
                "response_digest": digest[:16]}  # fmt: skip

    ctx.checkpoint()
    started = time.perf_counter()
    try:
        response = httpx.request(
            payload.method,
            payload.url,
            timeout=payload.timeout_seconds,
            headers={"Idempotency-Key": str(ctx.job_id), "User-Agent": "RescueAI/1.0"},
            follow_redirects=False,  # a redirect could point at a host outside the allow-list
        )
    except httpx.TimeoutException as exc:
        raise UpstreamTimeoutError(f"{payload.method} {host} timed out") from exc
    except httpx.TransportError as exc:
        raise UpstreamUnavailableError(f"{payload.method} {host} unreachable") from exc

    status = response.status_code
    if status == 429:
        raise RateLimitedError(f"{host} returned 429", retry_after_seconds=_retry_after(response))
    if status == 408 or status >= 500:
        raise UpstreamUnavailableError(f"{host} returned HTTP {status}")
    if status >= 400:
        raise UpstreamRejectedError(f"{host} rejected the request with HTTP {status}")
    return {
        "simulated": False,
        "status_code": status,
        "method": payload.method,
        "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        "response_bytes": len(response.content),
    }
