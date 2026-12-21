"""Applies a payload's optional ``simulate`` block (see ``SimulationSpec``)."""

from typing import Any

from rescueai.jobs.context import JobContext
from rescueai.jobs.errors import (
    InvalidJobInputError,
    JobConfigurationError,
    UpstreamTimeoutError,
    UpstreamUnavailableError,
)
from rescueai.schemas.job_payloads import SimulationSpec


def spec_of(payload: dict[str, Any]) -> SimulationSpec | None:
    raw = payload.get("simulate")
    return SimulationSpec.model_validate(raw) if raw is not None else None


def simulate_work(ctx: JobContext, spec: SimulationSpec | None, *, default_ms: int = 300) -> None:
    """Spend the simulated duration (cooperatively), then fail if the spec says so."""
    duration_ms = spec.duration_ms if spec is not None else default_ms
    if spec is not None and spec.outcome == "timeout":
        # Run until the deadline; ``wait`` raises ExecutionTimeoutError at the limit.
        ctx.wait(ctx.settings.task_soft_time_limit_seconds + 3600)
    ctx.wait(duration_ms / 1000)
    if spec is None:
        return
    failing_attempt = ctx.attempt_number <= spec.failures_before_success
    match spec.outcome:
        case "fail_transient":
            raise UpstreamUnavailableError(
                "simulated upstream outage: HTTP 503 Service Unavailable from inventory-api"
            )
        case "fail_permanent":
            raise InvalidJobInputError(
                "simulated validation failure: field 'customer_id' failed schema check "
                "(expected integer, got null)"
            )
        case "flaky" if failing_attempt:
            raise UpstreamTimeoutError(
                f"simulated timeout: upstream did not respond within 5s "
                f"(attempt {ctx.attempt_number})"
            )
        case "crash" if failing_attempt:
            if not ctx.settings.simulation_allow_crash:
                raise JobConfigurationError(
                    "crash simulation is disabled (SIMULATION_ALLOW_CRASH=false)"
                )
            ctx.crash()
        case _:
            return
