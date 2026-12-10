"""Celery application and smoke-test task."""

import logging

from celery import Celery
from kombu import Queue

from backend.core.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

celery_app = Celery("learnpath_ai", broker=settings.redis_url)
celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    enable_utc=True,
    timezone="Asia/Kolkata",
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_ignore_result=True,
    broker_connection_retry_on_startup=True,
    task_default_queue="maintenance",
    task_queues=(Queue("emails"), Queue("maintenance")),
    task_routes={
        "backend.jobs.emails.*": {"queue": "emails"},
        "backend.jobs.maintenance.*": {"queue": "maintenance"},
    },
    # Scheduled jobs will be added when their behavior is implemented.
    beat_schedule={},
)


@celery_app.task(name="backend.jobs.maintenance.ping")
def ping() -> str:
    logger.info("Celery smoke-test ping")
    return "pong"
