import os
from urllib.parse import urlparse, urlunparse

import pytest
from alembic import command
from alembic.config import Config
from dotenv import load_dotenv
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

load_dotenv("backend/.env")

# ---------------------------------------------------------------------------
# Test environment - dedicated test database only
# ---------------------------------------------------------------------------

_DEV_DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql+psycopg2://localhost/learnpath_ai")
_TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
if not _TEST_DATABASE_URL:
    parsed = urlparse(_DEV_DATABASE_URL)
    db_name = (parsed.path or "/learnpath_ai").lstrip("/")
    test_db_name = f"{db_name}_test"
    _TEST_DATABASE_URL = urlunparse(parsed._replace(path=f"/{test_db_name}"))

os.environ["DATABASE_URL"] = _TEST_DATABASE_URL
os.environ.setdefault("JWT_SECRET", "test-secret-key-at-least-32-chars-long")
os.environ.setdefault("JWT_ALGORITHM", "HS256")
os.environ.setdefault("JWT_ISSUER", "learnpath-ai")
os.environ.setdefault("ACCESS_TOKEN_TTL_MINUTES", "15")
os.environ.setdefault("REFRESH_TOKEN_TTL_DAYS", "7")
os.environ.setdefault("INVITATION_TTL_DAYS", "7")
os.environ.setdefault("PASSWORD_MIN_LENGTH", "10")
os.environ.setdefault("REFRESH_COOKIE_NAME", "refresh_token")
os.environ.setdefault("REFRESH_COOKIE_PATH", "/auth")
os.environ.setdefault("COOKIE_SECURE", "false")
os.environ.setdefault("COOKIE_SAMESITE", "lax")
os.environ.setdefault("CORS_ORIGINS", "http://localhost:5173")
os.environ.setdefault("FRONTEND_URL", "http://localhost:5173")
os.environ.setdefault("LOGIN_RATE_LIMIT", "10/minute")
os.environ.setdefault("LLM_PROVIDER", "fake")

from backend.core.config import reset_settings  # noqa: E402
from backend.db import reset_db_state  # noqa: E402

reset_settings()
reset_db_state()

from backend.jobs.celery_app import celery_app  # noqa: E402

celery_app.conf.update(task_always_eager=True, task_eager_propagates=True)


def _ensure_test_database_exists(dev_url: str, test_url: str) -> None:
    dev = urlparse(dev_url)
    test = urlparse(test_url)
    test_db = (test.path or "").lstrip("/")
    if not test_db:
        raise RuntimeError("TEST_DATABASE_URL must include a database name")
    admin_url = urlunparse(dev._replace(path="/postgres"))
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": test_db}
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{test_db}"'))
    finally:
        admin_engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def _test_database_env():
    _ensure_test_database_exists(_DEV_DATABASE_URL, _TEST_DATABASE_URL)
    old = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = _TEST_DATABASE_URL
    reset_settings()
    reset_db_state()
    yield
    if old is not None:
        os.environ["DATABASE_URL"] = old
    reset_settings()
    reset_db_state()


@pytest.fixture(scope="session")
def alembic_cfg():
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", _TEST_DATABASE_URL.replace("%", "%%"))
    return cfg


@pytest.fixture(scope="session")
def engine(alembic_cfg, _test_database_env):
    eng = create_engine(_TEST_DATABASE_URL)
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")
    yield eng
    command.downgrade(alembic_cfg, "base")
    eng.dispose()


@pytest.fixture
def conn(engine):
    with engine.connect() as connection:
        trans = connection.begin()
        yield connection
        trans.rollback()


# ---------------------------------------------------------------------------
# Test-data helpers
# ---------------------------------------------------------------------------

def make_org(conn, slug="test-org"):
    return conn.execute(
        text("INSERT INTO organizations (name, slug) VALUES (:n, :s) RETURNING id"),
        {"n": "Test Org", "s": slug},
    ).scalar_one()


def make_user(conn, org_id, email="user@test.com", role="admin"):
    return conn.execute(
        text(
            "INSERT INTO users (organization_id, user_name, email, password_hash, role) "
            "VALUES (:oid, 'Test User', :email, 'argon2hash', :role) RETURNING id"
        ),
        {"oid": org_id, "email": email, "role": role},
    ).scalar_one()


def make_course(conn, org_id, title="Test Course"):
    return conn.execute(
        text(
            "INSERT INTO courses (organization_id, title) "
            "VALUES (:oid, :title) RETURNING id"
        ),
        {"oid": org_id, "title": title},
    ).scalar_one()


def make_module(conn, course_id, order_index, **kw):
    return conn.execute(
        text(
            "INSERT INTO modules "
            "(course_id, title, content_type, content_url, content_text, "
            "difficulty, skill_tag, order_index) "
            "VALUES (:cid, :title, :ct, :curl, :ctxt, :diff, :st, :oi) RETURNING id"
        ),
        {
            "cid": course_id,
            "title": kw.get("title", f"Module {order_index}"),
            "ct": kw.get("content_type", "text"),
            "curl": kw.get("content_url"),
            "ctxt": kw.get("content_text", "Some content"),
            "diff": kw.get("difficulty", "beginner"),
            "st": kw.get("skill_tag", "python"),
            "oi": order_index,
        },
    ).scalar_one()


def make_enrollment(conn, org_id, user_id, course_id):
    return conn.execute(
        text(
            "INSERT INTO enrollments (organization_id, user_id, course_id) "
            "VALUES (:oid, :uid, :cid) RETURNING id"
        ),
        {"oid": org_id, "uid": user_id, "cid": course_id},
    ).scalar_one()


def make_assessment(conn, course_id, ass_type="onboarding", module_id=None,
                    title="Test Assessment"):
    return conn.execute(
        text(
            "INSERT INTO assessments (course_id, module_id, ass_type, title) "
            "VALUES (:cid, :mid, :atype, :title) RETURNING id"
        ),
        {"cid": course_id, "mid": module_id, "atype": ass_type, "title": title},
    ).scalar_one()


def make_attempt(conn, enrollment_id, assessment_id, total_score=80):
    return conn.execute(
        text(
            "INSERT INTO assessment_attempts (enrollment_id, assessment_id, total_score) "
            "VALUES (:eid, :aid, :score) RETURNING id"
        ),
        {"eid": enrollment_id, "aid": assessment_id, "score": total_score},
    ).scalar_one()


def make_invitation(conn, org_id, invited_by, email="invite@test.com",
                    token_hash="abc123"):
    return conn.execute(
        text(
            "INSERT INTO invitations "
            "(organization_id, invited_by, user_name, email, role, token_hash, expires_at) "
            "VALUES (:oid, :iby, 'Invitee', :email, 'learner', :th, "
            "now() + interval '7 days') RETURNING id"
        ),
        {"oid": org_id, "iby": invited_by, "email": email, "th": token_hash},
    ).scalar_one()


def make_path(conn, enrollment_id, attempt_id, is_active=True):
    return conn.execute(
        text(
            "INSERT INTO learner_paths (enrollment_id, attempt_id, is_active) "
            "VALUES (:eid, :aid, :active) RETURNING id"
        ),
        {"eid": enrollment_id, "aid": attempt_id, "active": is_active},
    ).scalar_one()


# ---------------------------------------------------------------------------
# Auth test fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def fake_email_sender():
    from backend.services.email_sender import FakeEmailSender

    return FakeEmailSender()


@pytest.fixture
def fake_llm_client():
    from backend.llm.fake_client import FakeLLMClient

    return FakeLLMClient()


@pytest.fixture
def db_session(engine):
    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def app(db_session, fake_email_sender, fake_llm_client):
    from backend.auth.dependencies import require_admin, require_learner
    from backend.auth.router import limiter as auth_limiter
    from backend.db import get_db_session
    from backend.main import create_app

    reset_settings()
    try:
        auth_limiter._storage.reset()
    except Exception:
        pass
    application = create_app(
        email_sender=fake_email_sender,
        llm_client=fake_llm_client,
    )

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    application.dependency_overrides[get_db_session] = override_get_db

    @application.get("/test/admin-only")
    def admin_only(current_user=Depends(require_admin)):
        return {"ok": True, "role": current_user.role}

    @application.get("/test/learner-only")
    def learner_only(current_user=Depends(require_learner)):
        return {"ok": True, "role": current_user.role}

    return application


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c
