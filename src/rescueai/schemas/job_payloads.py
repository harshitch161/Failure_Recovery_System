"""Strictly-validated payloads for each job type.

Every model forbids unknown fields and uses strict types ("500" is not accepted for an int).
Payloads must never carry credentials: a job that needs a secret must reference it by name
(resolved server-side), not embed it. Payloads are stored and returned by the job-detail
endpoint, so anything placed here is visible to whoever can read the job.
"""

from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SimulationSpec(_StrictModel):
    """Deterministic fault injection for demos and tests (optional on every job type).

    * ``succeed``         - work normally.
    * ``fail_transient``  - every attempt fails with a retryable error (=> DEAD_LETTER).
    * ``fail_permanent``  - fails with a non-retryable validation error (=> FAILED, no retry).
    * ``flaky``           - the first ``failures_before_success`` attempts fail transiently,
                            then the job succeeds (=> recovered by automatic retry).
    * ``timeout``         - runs past the execution time limit (=> TIMED_OUT, retried).
    * ``crash``           - the worker process dies mid-attempt on the first
                            ``failures_before_success`` attempts (=> INTERRUPTED, recovered by
                            the stale-job sweeper). Disabled unless SIMULATION_ALLOW_CRASH=true.
    """

    outcome: Literal["succeed", "fail_transient", "fail_permanent", "flaky", "timeout", "crash"] = (
        "succeed"
    )
    failures_before_success: Annotated[int, Field(ge=1, le=9)] = 2
    duration_ms: Annotated[int, Field(ge=0, le=30_000)] = 300


class ApiCallPayload(_StrictModel):
    """Simulates calling an external HTTP API."""

    url: Annotated[str, StringConstraints(min_length=1, max_length=2048)]
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    timeout_seconds: Annotated[float, Field(gt=0, le=60)] = 10.0
    simulate: SimulationSpec | None = None

    @field_validator("url")
    @classmethod
    def _http_url_without_credentials(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("url must be an absolute http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise ValueError("url must not embed credentials")
        return value


class EtlPayload(_StrictModel):
    """Simulates an extract-transform-load run between two named datasets."""

    source_dataset: Identifier
    target_table: Identifier
    batch_size: Annotated[int, Field(ge=1, le=10_000)] = 500
    simulate: SimulationSpec | None = None


class ReportPayload(_StrictModel):
    """Simulates generating a report."""

    report_type: Literal["daily_summary", "failure_summary", "job_stats"]
    period_days: Annotated[int, Field(ge=1, le=365)] = 7
    output_format: Literal["json", "csv"] = "json"
    simulate: SimulationSpec | None = None
