from rescueai.core.config import get_settings
from rescueai.worker.celery_app import (
    ANALYZE_TASK,
    EXECUTE_TASK,
    QUEUE_NAME,
    celery_app,
    visibility_timeout_for,
)


def test_broker_comes_from_settings_not_hardcoded() -> None:
    assert celery_app.conf.broker_url == get_settings().broker_url


def test_at_least_once_delivery_settings() -> None:
    conf = celery_app.conf
    assert conf.task_acks_late is True  # ack after completion => redelivery after a crash
    assert conf.task_reject_on_worker_lost is True
    assert conf.worker_prefetch_multiplier == 1


def test_postgres_is_source_of_truth_so_no_result_backend() -> None:
    assert celery_app.conf.task_ignore_result is True
    assert not celery_app.conf.result_backend


def test_safe_serialization_only() -> None:
    assert celery_app.conf.task_serializer == "json"
    assert list(celery_app.conf.accept_content) == ["json"]  # never unpickle broker messages


def test_queue_and_visibility_timeout_exceeds_hard_time_limit() -> None:
    settings = get_settings()
    assert celery_app.conf.task_default_queue == QUEUE_NAME
    visibility = celery_app.conf.broker_transport_options["visibility_timeout"]
    assert visibility == visibility_timeout_for(settings)
    # Otherwise Redis would redeliver a task that is still legitimately running.
    assert visibility > settings.task_hard_time_limit_seconds


def test_time_limits_come_from_settings() -> None:
    settings = get_settings()
    assert celery_app.conf.task_soft_time_limit == settings.task_soft_time_limit_seconds
    assert celery_app.conf.task_time_limit == settings.task_hard_time_limit_seconds
    assert celery_app.conf.task_time_limit > celery_app.conf.task_soft_time_limit


def test_execute_and_analyze_tasks_are_registered() -> None:
    celery_app.loader.import_default_modules()
    user_tasks = {name for name in celery_app.tasks if not name.startswith("celery.")}
    assert user_tasks == {EXECUTE_TASK, ANALYZE_TASK}
