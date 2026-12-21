"""Cost and availability guards around the LLM, backed by Redis (short-lived counters only).

* Daily token budget: ``ai:tokens:<YYYYMMDD>`` (expires after 2 days). Over budget => fallback.
* Circuit breaker: after N infrastructure failures within the window, stop calling the API for
  ``open_seconds``. Prevents every failed job from waiting on a dead endpoint.

If Redis itself is unreachable the guard says "do not call" (fail closed): spending money with
no budget accounting is the worse failure mode, and the fallback still produces an analysis.
"""

from datetime import UTC, datetime
from typing import Any, cast

from redis import Redis
from redis.exceptions import RedisError

from rescueai.core.logging import get_logger

logger = get_logger(__name__)

_FAILURES_KEY = "ai:circuit:failures"
_OPEN_KEY = "ai:circuit:open"
_FAILURE_WINDOW_SECONDS = 120


class AIGuard:
    def __init__(
        self,
        redis: Redis,
        *,
        daily_token_budget: int,
        failure_threshold: int,
        open_seconds: int,
    ) -> None:
        self._redis = redis
        self._budget = daily_token_budget
        self._threshold = failure_threshold
        self._open_seconds = open_seconds

    @staticmethod
    def _budget_key(now: datetime | None = None) -> str:
        return f"ai:tokens:{(now or datetime.now(UTC)).strftime('%Y%m%d')}"

    def blocked_reason(self) -> str | None:
        """``None`` if a call may proceed, otherwise the fallback reason."""
        try:
            if self._redis.exists(_OPEN_KEY):
                return "circuit_open"
            if self._budget > 0:
                used = int(cast(Any, self._redis.get(self._budget_key())) or 0)
                if used >= self._budget:
                    return "budget_exhausted"
        except RedisError as exc:
            logger.warning("ai_guard_unavailable", error_type=type(exc).__name__)
            return "guard_unavailable"
        return None

    def record_usage(self, tokens: int) -> None:
        try:
            key = self._budget_key()
            pipe = self._redis.pipeline()
            pipe.incrby(key, max(0, tokens))
            pipe.expire(key, 2 * 86400)
            pipe.delete(_FAILURES_KEY)  # a success closes the failure streak
            pipe.execute()
        except RedisError as exc:
            logger.warning("ai_usage_not_recorded", error_type=type(exc).__name__)

    def record_failure(self) -> None:
        try:
            failures = int(cast(Any, self._redis.incr(_FAILURES_KEY)))
            if failures == 1:
                self._redis.expire(_FAILURES_KEY, _FAILURE_WINDOW_SECONDS)
            if failures >= self._threshold:
                self._redis.set(_OPEN_KEY, "1", ex=self._open_seconds)
                self._redis.delete(_FAILURES_KEY)
                logger.warning("ai_circuit_opened", open_seconds=self._open_seconds)
        except RedisError as exc:
            logger.warning("ai_failure_not_recorded", error_type=type(exc).__name__)
