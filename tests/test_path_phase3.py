"""Path Phase 3 tests: regenerate 409 rules, happy path, LLM failure, rate limit (tests 15-18)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from backend.auth.router import limiter as auth_limiter
from backend.core.config import reset_settings
from backend.llm.client import LLMProviderError

from tests.test_path_phase2 import (
    _auth,
    _enroll,
    _full_setup,
    _generate_url,
    _get_url,
    _make_assessment,
    _make_attempt,
    _make_learner,
    _make_published_course,
    _add_module,
    _register_admin,
    _valid_llm_response,
)


def _regen_url(enrollment_id: int) -> str:
    return f"/learner/enrollments/{enrollment_id}/path/regenerate"


# ---------------------------------------------------------------------------
# Test 15: 409 rules for regenerate
# ---------------------------------------------------------------------------

def test_regenerate_409_rules(client, db_session, app, monkeypatch):
    # Keep rate limit high so business-logic 409s surface instead of 429s
    monkeypatch.setenv("PATH_REGENERATE_RATE_LIMIT", "100/minute")
    reset_settings()

    _, admin_user = _register_admin(client, name="Org15r", email="admin-15r@path.com")
    org_id = admin_user["organization_id"]
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    module_id = _add_module(db_session, course_id, order_index=1, skill_tag="python")

    # ---- Case 1: status not 'active' (enrollment in assessment_pending) ----
    t1, l1 = _make_learner(db_session, org_id, email="l1-15r@path.com")
    e1 = _enroll(db_session, org_id, l1.id, course_id)
    _make_attempt(db_session, e1, assessment_id)

    resp = client.post(_regen_url(e1), headers=_auth(t1))
    assert resp.status_code == 409
    assert "active status" in resp.json()["detail"].lower()

    # ---- Case 2: status 'active' but no active path ----
    db_session.execute(
        text("UPDATE enrollments SET status = 'active' WHERE id = :eid"),
        {"eid": e1},
    )

    resp = client.post(_regen_url(e1), headers=_auth(t1))
    assert resp.status_code == 409
    assert "no path" in resp.json()["detail"].lower()

    # ---- Case 3: active path is personalized (fallback_used=False) ----
    t3, l3 = _make_learner(db_session, org_id, email="l3-15r@path.com")
    e3 = _enroll(db_session, org_id, l3.id, course_id)
    _make_attempt(db_session, e3, assessment_id)
    app.state.llm_client.queue_response(_valid_llm_response([module_id]))
    resp = client.post(_generate_url(e3), headers=_auth(t3))
    assert resp.status_code == 201
    assert resp.json()["fallback_used"] is False

    resp = client.post(_regen_url(e3), headers=_auth(t3))
    assert resp.status_code == 409
    assert "already personalized" in resp.json()["detail"].lower()

    # ---- Case 4: cap reached (PATH_MAX_REGENERATIONS=0) ----
    monkeypatch.setenv("PATH_MAX_REGENERATIONS", "0")
    monkeypatch.setenv("PATH_REGENERATE_RATE_LIMIT", "100/minute")
    reset_settings()
    try:
        t4, l4 = _make_learner(db_session, org_id, email="l4-15r@path.com")
        e4 = _enroll(db_session, org_id, l4.id, course_id)
        _make_attempt(db_session, e4, assessment_id)
        # Empty LLM queue → fallback path
        resp = client.post(_generate_url(e4), headers=_auth(t4))
        assert resp.status_code == 201
        assert resp.json()["fallback_used"] is True

        resp = client.post(_regen_url(e4), headers=_auth(t4))
        assert resp.status_code == 409
        assert "maximum" in resp.json()["detail"].lower()
    finally:
        reset_settings()


# ---------------------------------------------------------------------------
# Test 16: Happy path regenerate
# ---------------------------------------------------------------------------

def test_regenerate_happy_path(client, db_session, app):
    lt, l, org_id, course_id, assessment_id, module_id, e_id = _full_setup(
        db_session, client, org_name="Org16r", admin_email="a-16r@path.com",
        learner_email="l-16r@path.com",
    )
    _make_attempt(db_session, e_id, assessment_id)

    # Generate initial fallback path (empty LLM queue → fallback)
    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201
    old_path_id = resp.json()["path_id"]
    assert resp.json()["fallback_used"] is True

    welcome_count_before = db_session.execute(
        text("SELECT count(*) FROM email_logs WHERE enrollment_id = :eid"),
        {"eid": e_id},
    ).scalar_one()

    # Queue valid LLM response for regenerate
    app.state.llm_client.queue_response(_valid_llm_response([module_id]))

    resp = client.post(_regen_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201
    data = resp.json()
    new_path_id = data["path_id"]
    assert new_path_id != old_path_id
    assert data["fallback_used"] is False
    assert data["enrollment_id"] == e_id
    assert len(data["items"]) > 0

    # Old path must be inactive
    is_old_active = db_session.execute(
        text("SELECT is_active FROM learner_paths WHERE id = :pid"),
        {"pid": old_path_id},
    ).scalar_one()
    assert is_old_active is False

    # No new welcome email row (not inserted on regenerate)
    welcome_count_after = db_session.execute(
        text("SELECT count(*) FROM email_logs WHERE enrollment_id = :eid"),
        {"eid": e_id},
    ).scalar_one()
    assert welcome_count_after == welcome_count_before

    # Enrollment status unchanged (stays 'active')
    status = db_session.execute(
        text("SELECT status FROM enrollments WHERE id = :eid"),
        {"eid": e_id},
    ).scalar_one()
    assert status == "active"

    # GET path returns new path
    resp = client.get(_get_url(e_id), headers=_auth(lt))
    assert resp.status_code == 200
    assert resp.json()["path_id"] == new_path_id


# ---------------------------------------------------------------------------
# Test 17: LLM failure — save nothing, old path unchanged, cap count unaffected
# ---------------------------------------------------------------------------

def test_regenerate_llm_failure(client, db_session, app, monkeypatch):
    # Keep rate limit high so error-code assertions aren't shadowed by 429s
    monkeypatch.setenv("PATH_REGENERATE_RATE_LIMIT", "100/minute")
    reset_settings()

    lt, l, org_id, course_id, assessment_id, module_id, e_id = _full_setup(
        db_session, client, org_name="Org17r", admin_email="a-17r@path.com",
        learner_email="l-17r@path.com",
    )
    _make_attempt(db_session, e_id, assessment_id)

    # Generate initial fallback path
    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201
    original_path_id = resp.json()["path_id"]

    def _path_count() -> int:
        return db_session.execute(
            text("SELECT count(*) FROM learner_paths WHERE enrollment_id = :eid"),
            {"eid": e_id},
        ).scalar_one()

    path_count_after_generate = _path_count()

    # --- 503: LLM not configured ---
    llm = app.state.llm_client
    llm.not_configured = True
    try:
        resp = client.post(_regen_url(e_id), headers=_auth(lt))
        assert resp.status_code == 503
        assert "unavailable" in resp.json()["detail"].lower()
    finally:
        llm.not_configured = False

    assert _path_count() == path_count_after_generate
    is_active = db_session.execute(
        text("SELECT is_active FROM learner_paths WHERE id = :pid"),
        {"pid": original_path_id},
    ).scalar_one()
    assert is_active is True

    # --- 502: provider error ---
    llm.queue_response(LLMProviderError("provider down"))
    resp = client.post(_regen_url(e_id), headers=_auth(lt))
    assert resp.status_code == 502
    assert "unavailable" in resp.json()["detail"].lower()

    # Still no new path row; cap (regen_count) is still 0
    assert _path_count() == path_count_after_generate
    regen_count = _path_count() - 1
    assert regen_count == 0


# ---------------------------------------------------------------------------
# Test 18: Rate limit — 429 on second call, Retry-After header present
# ---------------------------------------------------------------------------

def test_regenerate_rate_limit(client, db_session, app, monkeypatch):
    monkeypatch.setenv("PATH_REGENERATE_RATE_LIMIT", "1/minute")
    reset_settings()
    try:
        auth_limiter._storage.reset()
    except Exception:
        pass

    try:
        lt, l, org_id, course_id, assessment_id, module_id, e_id = _full_setup(
            db_session, client, org_name="Org18r", admin_email="a-18r@path.com",
            learner_email="l-18r@path.com",
        )
        _make_attempt(db_session, e_id, assessment_id)

        # Generate initial fallback path
        resp = client.post(_generate_url(e_id), headers=_auth(lt))
        assert resp.status_code == 201
        assert resp.json()["fallback_used"] is True

        # First regenerate — allowed
        app.state.llm_client.queue_response(_valid_llm_response([module_id]))
        resp = client.post(_regen_url(e_id), headers=_auth(lt))
        assert resp.status_code == 201

        # Second regenerate — rate limit exceeded
        resp = client.post(_regen_url(e_id), headers=_auth(lt))
        assert resp.status_code == 429
        assert "retry-after" in resp.headers
    finally:
        reset_settings()
