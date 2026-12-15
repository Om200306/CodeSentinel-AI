from app.celery_app import DEFAULT_TASK_RETRY_POLICY, celery_app
from app.config import settings
from app.tasks.health_tasks import ping_task


def test_celery_app_configuration():
    assert celery_app.main == "codesentinel"
    assert celery_app.conf.broker_url == settings.effective_celery_broker_url
    assert celery_app.conf.result_backend == settings.effective_celery_result_backend
    assert celery_app.conf.task_serializer == "json"
    assert celery_app.conf.result_serializer == "json"
    assert celery_app.conf.accept_content == ["json"]
    assert celery_app.conf.task_track_started is True
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.worker_concurrency == settings.CELERY_WORKER_CONCURRENCY
    assert celery_app.conf.task_soft_time_limit == settings.CELERY_TASK_SOFT_TIME_LIMIT
    assert celery_app.conf.task_time_limit == settings.CELERY_TASK_TIME_LIMIT
    assert celery_app.conf.broker_connection_retry_on_startup is True
    assert DEFAULT_TASK_RETRY_POLICY["max_retries"] == 3


def test_ping_task_registered_and_executes_eagerly():
    assert "codesentinel.tasks.ping" in celery_app.tasks

    prev_always_eager = celery_app.conf.get("task_always_eager", False)
    prev_eager_propagates = celery_app.conf.get("task_eager_propagates", False)
    prev_broker = celery_app.conf.get("broker_url")
    prev_backend = celery_app.conf.get("result_backend")
    prev_cached_backend = celery_app.__dict__.pop("backend", None)

    celery_app.conf.update(
        task_always_eager=True,
        task_eager_propagates=True,
        broker_url="memory://",
        result_backend="cache+memory://",
    )
    try:
        async_result = ping_task.delay("hello-celery")
        result = async_result.get(timeout=5)
    finally:
        celery_app.conf.update(
            task_always_eager=prev_always_eager,
            task_eager_propagates=prev_eager_propagates,
            broker_url=prev_broker,
            result_backend=prev_backend,
        )
        celery_app.__dict__.pop("backend", None)
        if prev_cached_backend is not None:
            celery_app.__dict__["backend"] = prev_cached_backend

    assert result["status"] == "ok"
    assert result["echo"] == "hello-celery"
    assert "timestamp" in result
