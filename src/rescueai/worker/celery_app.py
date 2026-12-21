"""Celery application.

Run a worker:  celery -A rescueai.worker.celery_app:celery_app worker --loglevel=INFO

Design choices that matter for reliability:

* ``task_acks_late`` + ``task_reject_on_worker_lost``: a message is acknowledged only AFTER the
  task finishes, so if a worker dies mid-task the broker redelivers it. That gives
  *at-least-once delivery*, NOT exactly-once execution; the executor's claim logic drops
  duplicates (see ``services/execution.py``).
* ``worker_prefetch_multiplier=1``: a worker takes one task at a time, so one slow job cannot
  hide queued jobs behind it and a crash strands at most one message.
* No result backend and ``task_ignore_result``: PostgreSQL is the durable source of truth for job
  state and history. Redis only carries messages.
* Time limits: the soft limit raises ``SoftTimeLimitExceeded`` inside the handler (attempt =>
  TIMED_OUT, retryable); the hard limit kills the child process (attempt => INTERRUPTED, found by
  the sweeper). Handlers also check a cooperative deadline at every checkpoint.
* ``visibility_timeout`` (Redis transport): if a task is not acked within this window Redis
  redelivers it, so it MUST exceed the hard time limit or running jobs get duplicated.
"""

from celery import Celery

from rescueai.core.config import Settings, get_settings

QUEUE_NAME = "rescueai"
EXECUTE_TASK = "rescueai.execute_job"
ANALYZE_TASK = "rescueai.analyze_job"


def visibility_timeout_for(settings: Settings) -> int:
    return max(3600, settings.task_hard_time_limit_seconds * 2)


def create_celery_app() -> Celery:
    settings = get_settings()
    app = Celery("rescueai", broker=settings.broker_url, include=["rescueai.worker.tasks"])
    app.conf.update(
        task_default_queue=QUEUE_NAME,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=1,
        task_ignore_result=True,
        task_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_soft_time_limit=settings.task_soft_time_limit_seconds,
        task_time_limit=settings.task_hard_time_limit_seconds,
        # Keep retrying the broker connection at worker start (e.g. Redis still booting).
        broker_connection_retry_on_startup=True,
        broker_connection_timeout=3,
        # Publishing is done by the outbox relay, which has its own retry loop: fail fast here.
        task_publish_retry=True,
        task_publish_retry_policy={
            "max_retries": 2,
            "interval_start": 0,
            "interval_step": 0.5,
            "interval_max": 1,
        },
        broker_transport_options={
            "visibility_timeout": visibility_timeout_for(settings),
            "socket_connect_timeout": 3,
            "socket_timeout": 5,
        },
        worker_hijack_root_logger=False,  # keep our structured logging
        worker_send_task_events=False,
    )
    return app


# Module-level instance because the Celery CLI needs an importable app object.
celery_app = create_celery_app()
