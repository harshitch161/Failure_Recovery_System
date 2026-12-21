"""Dispatcher process: outbox relay + retry scheduler + stale-job sweepers, in one loop.

Run:  python -m rescueai.worker.dispatcher

One instance is enough; more are safe (every scan uses FOR UPDATE SKIP LOCKED). It must keep
running for jobs to move: without it, new jobs stay PENDING (but are never lost).
"""

import contextlib
import signal
import threading
import time
from datetime import datetime
from pathlib import Path
from types import FrameType

from rescueai.core.config import Settings, get_settings
from rescueai.core.logging import configure_logging, get_logger
from rescueai.core.redis import ping_redis
from rescueai.core.startup import wait_for_dependencies
from rescueai.db.session import get_sessionmaker, ping_database
from rescueai.services.dispatcher import (
    Publisher,
    last_sweep_due,
    promote_due_retries,
    relay_outbox,
    sweep_stale_queued,
    sweep_stale_running,
)
from rescueai.services.execution import utcnow

logger = get_logger(__name__)

# Touched every loop; the container healthcheck fails if it goes stale (loop hung or crashed).
ALIVE_FILE = Path("/tmp/rescueai-dispatcher.alive")  # noqa: S108 - container-local, not shared


def run_once(
    settings: Settings, publisher: Publisher, *, last_sweep: datetime | None
) -> datetime | None:
    """One tick. Returns the time of the last sweep. Each step is isolated: a failure in one
    (e.g. Redis down for the relay) does not stop the others (retry promotion is DB-only)."""
    factory = get_sessionmaker()
    for name, step in (
        ("promote", lambda: promote_due_retries(factory, limit=settings.outbox_batch_size)),
        ("relay", lambda: relay_outbox(factory, publisher, batch_size=settings.outbox_batch_size)),
    ):
        try:
            step()
        except Exception as exc:
            logger.error("dispatcher_step_failed", step=name, error_type=type(exc).__name__)
    now = utcnow()
    if last_sweep_due(last_sweep, now, settings.dispatcher_sweep_interval_seconds):
        try:
            sweep_stale_running(factory, settings)
            sweep_stale_queued(factory, settings)
        except Exception as exc:
            logger.error("dispatcher_step_failed", step="sweep", error_type=type(exc).__name__)
        return now
    return last_sweep


def main() -> None:  # pragma: no cover - process entry point, exercised by Docker Compose
    from rescueai.worker.celery_app import celery_app
    from rescueai.worker.publisher import CeleryPublisher

    settings = get_settings()
    configure_logging(level=settings.log_level, json_logs=settings.use_json_logs)
    wait_for_dependencies(
        {
            "database": lambda: ping_database(settings.health_check_timeout_seconds),
            "redis": ping_redis,
        },
        max_wait_seconds=settings.startup_max_wait_seconds,
    )
    stop = threading.Event()

    def _stop(signum: int, _frame: FrameType | None) -> None:
        logger.info("dispatcher_stopping", signal=signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    publisher = CeleryPublisher(celery_app)
    logger.info("dispatcher_started", poll_interval=settings.dispatcher_poll_interval_seconds)
    last_sweep: datetime | None = None
    while not stop.is_set():
        last_sweep = run_once(settings, publisher, last_sweep=last_sweep)
        with contextlib.suppress(OSError):
            ALIVE_FILE.write_text(str(time.time()))
        stop.wait(settings.dispatcher_poll_interval_seconds)
    logger.info("dispatcher_stopped")


if __name__ == "__main__":  # pragma: no cover
    main()


def is_alive(max_age_seconds: float = 60) -> bool:
    """Used by the container healthcheck: ``python -c "...is_alive()..."``."""
    try:
        return time.time() - float(ALIVE_FILE.read_text()) < max_age_seconds
    except (OSError, ValueError):
        return False
