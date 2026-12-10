import re
from pathlib import Path

from backend.jobs.celery_app import celery_app, ping
from backend.jobs.docker_entrypoint import _database_url_with_docker_host


def test_celery_app_configuration():
    assert celery_app.conf.task_serializer == "json"
    assert celery_app.conf.result_serializer == "json"
    assert celery_app.conf.accept_content == ["json"]
    assert celery_app.conf.enable_utc is True
    assert celery_app.conf.timezone == "Asia/Kolkata"
    assert celery_app.conf.task_acks_late is True
    assert celery_app.conf.worker_prefetch_multiplier == 1
    assert celery_app.conf.task_ignore_result is True
    assert celery_app.conf.broker_connection_retry_on_startup is True
    assert celery_app.conf.task_default_queue == "maintenance"
    assert {queue.name for queue in celery_app.conf.task_queues} == {
        "emails",
        "maintenance",
    }
    assert celery_app.conf.task_routes == {
        "backend.jobs.emails.*": {"queue": "emails"},
        "backend.jobs.maintenance.*": {"queue": "maintenance"},
    }
    maintenance_route = celery_app.amqp.router.route(
        {}, ping.name, args=(), kwargs={}
    )
    email_route = celery_app.amqp.router.route(
        {}, "backend.jobs.emails.send", args=(), kwargs={}
    )
    assert maintenance_route["queue"].name == "maintenance"
    assert email_route["queue"].name == "emails"
    assert celery_app.conf.beat_schedule == {}


def test_ping_returns_pong():
    assert celery_app.conf.task_always_eager is True
    assert ping.delay().get() == "pong"


def test_docker_database_url_uses_host_gateway():
    assert _database_url_with_docker_host(
        "postgresql+psycopg2://localhost:5433/learnpath_ai?sslmode=disable"
    ) == (
        "postgresql+psycopg2://host.docker.internal:5433/"
        "learnpath_ai?sslmode=disable"
    )


def test_docker_files_do_not_embed_secrets():
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")

    dockerfile_secret_assignment = re.compile(
        r"(?im)^\s*(?:ARG|ENV)\s+\w*(?:SECRET|PASSWORD|TOKEN|API_KEY)\s*="
    )
    compose_secret_assignment = re.compile(
        r"(?im)^\s+\w*(?:SECRET|PASSWORD|TOKEN|API_KEY)\s*:\s*"
        r"(?!\$\{[^}]+\})['\"]?[^$\s#]"
    )

    assert not dockerfile_secret_assignment.search(dockerfile)
    assert not compose_secret_assignment.search(compose)
