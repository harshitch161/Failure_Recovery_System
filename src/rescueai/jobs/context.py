"""What a job handler receives. Handlers are plain functions ``(JobContext) -> dict``."""

import os
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from rescueai.core.config import Settings
from rescueai.jobs.errors import ExecutionTimeoutError, JobCancelledError


def _kill_process() -> None:  # pragma: no cover - would end the test run
    os._exit(137)


@dataclass
class JobContext:
    job_id: uuid.UUID
    attempt_id: uuid.UUID
    attempt_number: int
    payload: dict[str, Any]
    settings: Settings
    session_factory: sessionmaker[Session]
    deadline: float  # time.monotonic() value after which the attempt has timed out
    cancel_event: threading.Event = field(default_factory=threading.Event)
    # Simulated worker death. Replaced in tests so a "crash" does not end the test process.
    crash: Callable[[], None] = _kill_process
    sleep: Callable[[float], None] = time.sleep

    def checkpoint(self) -> None:
        """Call between units of work: stops the attempt at a SAFE point when it was cancelled
        or has run out of time. (Nothing can be safely interrupted mid-write.)"""
        if self.cancel_event.is_set():
            raise JobCancelledError("cancellation requested")
        if time.monotonic() >= self.deadline:
            raise ExecutionTimeoutError("attempt exceeded its execution time limit")

    def wait(self, seconds: float) -> None:
        """Sleep in small steps, honouring cancellation and the deadline."""
        end = time.monotonic() + seconds
        while True:
            self.checkpoint()
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            self.sleep(min(0.1, remaining))
