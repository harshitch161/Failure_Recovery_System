"""Exponential backoff with jitter.

``delay = min(cap, base * 2 ** (attempt - 1))`` then "equal jitter": half the delay is fixed,
half is random. Jitter spreads retries of many jobs that failed together (e.g. one upstream
outage) so they do not hammer the upstream in synchronized waves; keeping half fixed guarantees
a minimum wait, unlike "full jitter" which may retry almost immediately.
"""

import random
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class BackoffPolicy:
    base_seconds: float = 2.0
    max_seconds: float = 300.0

    def ceiling(self, attempt_number: int) -> float:
        """Delay before jitter, for the retry that follows ``attempt_number`` (1-based)."""
        exponent = max(0, attempt_number - 1)
        # Cap the exponent too, so a huge attempt number cannot overflow float math.
        return float(min(self.max_seconds, self.base_seconds * (2 ** min(exponent, 32))))

    def delay(
        self,
        attempt_number: int,
        *,
        retry_after_seconds: float | None = None,
        rng: Callable[[float, float], float] = random.uniform,
    ) -> float:
        ceiling = self.ceiling(attempt_number)
        jittered = ceiling / 2 + rng(0, ceiling / 2)
        if retry_after_seconds is not None:
            # Honour an upstream Retry-After, but never beyond our own cap.
            jittered = max(jittered, min(retry_after_seconds, self.max_seconds))
        return jittered
