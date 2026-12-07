"""Path Phase 2 tests: generate, GET path, has_active_path, race/lock (tests 1-4, 10-14)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from backend.auth.security import create_access_token, hash_password
from backend.llm.fake_client import FakeLLMClient
from backend.llm.prompts import LLMPathItemOutput, LLMPathOutput
from backend.models.user import User


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register_admin(client, *, name: str, email: str):
    resp = client.post(
        "/auth/register-organization",
        json={
            "organization_name": name,
            "user_name": "Admin",
            "email": email,
            "password": "password12345",
        },
    )
    assert resp.status_code == 201
    return resp.json()["access_token"], resp.json()["user"]


def _make_learner(db_session, org_id: int, *, email: str):
    user = User(
        organization_id=org_id,
        user_name="Learner",
        email=email,
        password_hash=hash_password("password12345"),
        role="learner",
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()
    token = create_access_token(user.id, user.organization_id, user.role)
    return token, user


def _make_admin_token(db_session, org_id: int, *, email: str):
    user = User(
        organization_id=org_id,
        user_name="Admin2",
        email=email,
        password_hash=hash_password("password12345"),
        role="admin",
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()
    token = create_access_token(user.id, user.organization_id, user.role)
    return token


def _add_module(db_session, course_id: int, *, order_index: int = 1,
                skill_tag: str = "python", title: str = "M",
                content_url: str | None = None, archived: bool = False) -> int:
    mid = db_session.execute(
        text(
            "INSERT INTO modules (course_id, title, content_type, content_url, content_text,"
            " difficulty, skill_tag, order_index)"
            " VALUES (:cid, :title, 'text', :curl, 'txt', 'beginner', :st, :oi) RETURNING id"
        ),
        {"cid": course_id, "title": title, "curl": content_url or f"http://v/{order_index}",
         "st": skill_tag, "oi": order_index},
    ).scalar_one()
    if archived:
        db_session.execute(
            text("UPDATE modules SET archived_at = now() WHERE id = :id"),
            {"id": mid},
        )
    return mid


def _make_published_course(db_session, org_id: int, *, title: str = "Course") -> int:
    return db_session.execute(
        text(
            "INSERT INTO courses (organization_id, title, status)"
            " VALUES (:oid, :title, 'published') RETURNING id"
        ),
        {"oid": org_id, "title": title},
    ).scalar_one()


def _make_assessment(db_session, course_id: int, *, status: str = "published") -> int:
    return db_session.execute(
        text(
            "INSERT INTO assessments (course_id, ass_type, title, status)"
            " VALUES (:cid, 'onboarding', 'OA', :status) RETURNING id"
        ),
        {"cid": course_id, "status": status},
    ).scalar_one()


def _enroll(db_session, org_id: int, user_id: int, course_id: int) -> int:
    return db_session.execute(
        text(
            "INSERT INTO enrollments (organization_id, user_id, course_id)"
            " VALUES (:oid, :uid, :cid) RETURNING id"
        ),
        {"oid": org_id, "uid": user_id, "cid": course_id},
    ).scalar_one()


def _make_attempt(db_session, enrollment_id: int, assessment_id: int,
                  skill_scores: dict | None = None) -> int:
    scores = skill_scores or {"python": 60}
    import json
    return db_session.execute(
        text(
            "INSERT INTO assessment_attempts (enrollment_id, assessment_id, attempt_number,"
            " skill_scores, total_score) VALUES (:eid, :aid, 1, CAST(:ss AS jsonb), 60) RETURNING id"
        ),
        {"eid": enrollment_id, "aid": assessment_id, "ss": json.dumps(scores)},
    ).scalar_one()


def _valid_llm_response(module_ids: list[int]) -> LLMPathOutput:
    """Build a valid LLM path response placing all modules."""
    items = [
        LLMPathItemOutput(module_id=mid, position=i + 1, skip=False, reason="Good module")
        for i, mid in enumerate(module_ids)
    ]
    return LLMPathOutput(items=items)


def _generate_url(enrollment_id: int) -> str:
    return f"/learner/enrollments/{enrollment_id}/path/generate"


def _get_url(enrollment_id: int) -> str:
    return f"/learner/enrollments/{enrollment_id}/path"


# ---------------------------------------------------------------------------
# Full setup helper
# ---------------------------------------------------------------------------

def _full_setup(db_session, client, *, org_name: str, admin_email: str, learner_email: str,
                skill_tag: str = "python"):
    """Returns (learner_token, learner, org_id, course_id, assessment_id, module_id, enrollment_id)."""
    _, admin_user = _register_admin(client, name=org_name, email=admin_email)
    org_id = admin_user["organization_id"]
    learner_token, learner = _make_learner(db_session, org_id, email=learner_email)
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    module_id = _add_module(db_session, course_id, order_index=1, skill_tag=skill_tag)
    enrollment_id = _enroll(db_session, org_id, learner.id, course_id)
    return learner_token, learner, org_id, course_id, assessment_id, module_id, enrollment_id


# ---------------------------------------------------------------------------
# Test 1: Auth — no token → 401, admin token → 403
# ---------------------------------------------------------------------------

def test_path_routes_require_learner_token(client, db_session):
    _, admin_user = _register_admin(client, name="Org1p", email="admin-1p@path.com")
    org_id = admin_user["organization_id"]
    admin_token = _make_admin_token(db_session, org_id, email="admin2-1p@path.com")

    for method, path in [
        ("POST", "/learner/enrollments/999/path/generate"),
        ("GET",  "/learner/enrollments/999/path"),
    ]:
        # No token → 401
        resp = client.request(method, path)
        assert resp.status_code == 401, f"{method} {path}: expected 401, got {resp.status_code}"

        # Admin token → 403
        resp = client.request(method, path, headers=_auth(admin_token))
        assert resp.status_code == 403, f"{method} {path}: expected 403, got {resp.status_code}"


# ---------------------------------------------------------------------------
# Test 2: Tenancy — another learner's enrollment returns 404
# ---------------------------------------------------------------------------

def test_path_routes_tenancy_404(client, db_session):
    _, admin_user = _register_admin(client, name="Org2p", email="admin-2p@path.com")
    org_id = admin_user["organization_id"]

    t1, l1 = _make_learner(db_session, org_id, email="l1-2p@path.com")
    t2, l2 = _make_learner(db_session, org_id, email="l2-2p@path.com")

    course_id = _make_published_course(db_session, org_id)
    _make_assessment(db_session, course_id)
    _add_module(db_session, course_id)
    e1 = _enroll(db_session, org_id, l1.id, course_id)

    for method, url in [
        ("POST", _generate_url(e1)),
        ("GET",  _get_url(e1)),
    ]:
        resp = client.request(method, url, headers=_auth(t2))
        assert resp.status_code == 404, f"{method} {url}: expected 404 for wrong learner"


# ---------------------------------------------------------------------------
# Test 3: 409 preconditions for generate
# ---------------------------------------------------------------------------

def test_generate_409_no_assessment_submitted(client, db_session):
    lt, l, org_id, course_id, assessment_id, module_id, e_id = _full_setup(
        db_session, client, org_name="Org3a", admin_email="a-3a@p.com", learner_email="l-3a@p.com"
    )
    # No attempt submitted
    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 409
    assert "assessment" in resp.json()["detail"].lower()


def test_generate_409_active_path_exists(client, db_session, app):
    lt, l, org_id, course_id, assessment_id, module_id, e_id = _full_setup(
        db_session, client, org_name="Org3b", admin_email="a-3b@p.com", learner_email="l-3b@p.com"
    )
    _make_attempt(db_session, e_id, assessment_id)

    # Set up fake client to return valid response
    llm: FakeLLMClient = app.state.llm_client
    llm.set_responses([_valid_llm_response([module_id])])

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201

    # Queue another response and try again
    llm.set_responses([_valid_llm_response([module_id])])
    resp2 = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp2.status_code == 409
    assert "already" in resp2.json()["detail"].lower()


def test_generate_409_course_not_published(client, db_session):
    _, admin_user = _register_admin(client, name="Org3c", email="a-3c@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-3c@p.com")

    # Create a course in draft status and directly enroll
    course_id = db_session.execute(
        text("INSERT INTO courses (organization_id, title, status) VALUES (:oid, 'C', 'draft') RETURNING id"),
        {"oid": org_id},
    ).scalar_one()
    assessment_id = _make_assessment(db_session, course_id)
    _add_module(db_session, course_id)
    e_id = _enroll(db_session, org_id, l.id, course_id)
    _make_attempt(db_session, e_id, assessment_id)

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 409
    assert "published" in resp.json()["detail"].lower()


def test_generate_409_no_modules(client, db_session):
    _, admin_user = _register_admin(client, name="Org3d", email="a-3d@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-3d@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    # No modules added
    e_id = _enroll(db_session, org_id, l.id, course_id)
    _make_attempt(db_session, e_id, assessment_id)

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 409
    assert "module" in resp.json()["detail"].lower()


def test_generate_409_all_modules_archived(client, db_session):
    _, admin_user = _register_admin(client, name="Org3e", email="a-3e@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-3e@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    _add_module(db_session, course_id, archived=True)
    e_id = _enroll(db_session, org_id, l.id, course_id)
    _make_attempt(db_session, e_id, assessment_id)

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 409


# ---------------------------------------------------------------------------
# Test 4: Happy path
# ---------------------------------------------------------------------------

def test_generate_happy_path(client, db_session, app):
    _, admin_user = _register_admin(client, name="Org4p", email="a-4p@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-4p@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    m1 = _add_module(db_session, course_id, order_index=1, skill_tag="python", title="Intro")
    m2 = _add_module(db_session, course_id, order_index=2, skill_tag="sql", title="Advanced")
    e_id = _enroll(db_session, org_id, l.id, course_id)
    _make_attempt(db_session, e_id, assessment_id, skill_scores={"python": 50, "sql": 70})

    llm: FakeLLMClient = app.state.llm_client
    llm.set_responses([
        LLMPathOutput(items=[
            LLMPathItemOutput(module_id=m1, position=1, skip=False, reason="Good start"),
            LLMPathItemOutput(module_id=m2, position=2, skip=False, reason="Next step"),
        ])
    ])

    before_activity = db_session.execute(
        text("SELECT last_activity_at FROM enrollments WHERE id = :id"), {"id": e_id}
    ).scalar_one()

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201
    body = resp.json()

    # Path shape
    assert "path_id" in body
    assert body["enrollment_id"] == e_id
    assert body["fallback_used"] is False
    assert "created_at" in body

    # Items
    items = body["items"]
    assert len(items) == 2
    placed = [i for i in items if not i["is_skipped"]]
    skipped = [i for i in items if i["is_skipped"]]
    assert len(placed) == 2
    assert len(skipped) == 0

    # Non-skipped first, ordered by position
    assert placed[0]["position"] == 1
    assert placed[1]["position"] == 2

    # Module fields present, no sensitive fields
    for item in items:
        assert "module_id" in item
        assert "title" in item
        assert "video_url" in item
        assert "is_skipped" in item
        assert "reason" in item
        # Sensitive fields must not appear
        assert "llm_model" not in item
        assert "latency_ms" not in item
        assert "raw_response" not in item
        assert "content_text" not in item
        assert "transcript" not in item
        assert "attempt_id" not in item
        assert "organization_id" not in item
        assert "user_id" not in item

    # Enrollment status changed to active
    enrollment_status = db_session.execute(
        text("SELECT status FROM enrollments WHERE id = :id"), {"id": e_id}
    ).scalar_one()
    assert enrollment_status == "active"

    # last_activity_at moved forward
    after_activity = db_session.execute(
        text("SELECT last_activity_at FROM enrollments WHERE id = :id"), {"id": e_id}
    ).scalar_one()
    assert after_activity >= before_activity

    # Exactly one active path
    active_count = db_session.execute(
        text("SELECT count(*) FROM learner_paths WHERE enrollment_id = :eid AND is_active = true"),
        {"eid": e_id},
    ).scalar_one()
    assert active_count == 1

    # llm_model, latency_ms, raw_response stored on path
    path_row = db_session.execute(
        text("SELECT llm_model, latency_ms, raw_response FROM learner_paths WHERE enrollment_id = :eid"),
        {"eid": e_id},
    ).one()
    assert path_row.llm_model == "fake-gemini-model"
    assert path_row.latency_ms is not None
    assert path_row.raw_response is not None

    # Exactly one pending welcome email_log
    welcome_count = db_session.execute(
        text(
            "SELECT count(*) FROM email_logs "
            "WHERE enrollment_id = :eid AND email_type = 'welcome' AND status = 'pending'"
        ),
        {"eid": e_id},
    ).scalar_one()
    assert welcome_count == 1


def test_generate_response_no_sensitive_top_level_fields(client, db_session, app):
    _, admin_user = _register_admin(client, name="Org4s", email="a-4s@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-4s@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    m1 = _add_module(db_session, course_id, order_index=1)
    e_id = _enroll(db_session, org_id, l.id, course_id)
    _make_attempt(db_session, e_id, assessment_id)

    llm: FakeLLMClient = app.state.llm_client
    llm.set_responses([_valid_llm_response([m1])])

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201
    raw = resp.text

    for forbidden in ["llm_model", "latency_ms", "raw_response", "attempt_id",
                      "organization_id", "user_id", "content_text", "transcript"]:
        assert forbidden not in raw, f"Response leaks {forbidden!r}"


# ---------------------------------------------------------------------------
# Test 10: No lock held during LLM call
# ---------------------------------------------------------------------------

def test_no_lock_during_llm_call(client, db_session, app, engine):
    _, admin_user = _register_admin(client, name="Org10p", email="a-10p@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-10p@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    m1 = _add_module(db_session, course_id, order_index=1)
    e_id = _enroll(db_session, org_id, l.id, course_id)
    _make_attempt(db_session, e_id, assessment_id)

    lock_succeeded = []

    def response_with_lock_check(system_prompt, user_prompt, response_model):
        # Try to update the enrollment row from a separate session.
        # If a FOR UPDATE lock were still held, this would time out.
        sep_engine = create_engine(engine.url, connect_args={"options": "-c lock_timeout=1000"})
        try:
            with sep_engine.connect() as conn:
                conn.execute(
                    text("UPDATE enrollments SET last_activity_at = now() WHERE id = :id"),
                    {"id": e_id},
                )
                conn.commit()
                lock_succeeded.append(True)
        finally:
            sep_engine.dispose()
        return _valid_llm_response([m1])

    llm: FakeLLMClient = app.state.llm_client
    llm.queue_response(response_with_lock_check)

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201
    assert lock_succeeded == [True], "Separate session could not update enrollment — lock was held during LLM call"


# ---------------------------------------------------------------------------
# Test 11: Race condition — 409 when active path inserted by another session
# ---------------------------------------------------------------------------

def test_race_condition_returns_409(client, db_session, app):
    _, admin_user = _register_admin(client, name="Org11p", email="a-11p@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-11p@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    m1 = _add_module(db_session, course_id, order_index=1)
    e_id = _enroll(db_session, org_id, l.id, course_id)
    attempt_id = _make_attempt(db_session, e_id, assessment_id)

    def response_inserting_race(system_prompt, user_prompt, response_model):
        # Insert an active path using the shared test session (between step 1 commit
        # and step 3 re-check), simulating a concurrent request winning the race.
        # After step 1 commits its savepoint, the shared session is in a new transaction;
        # this insert is visible to step 3's re-check on the same session.
        db_session.execute(
            text(
                "INSERT INTO learner_paths (enrollment_id, attempt_id, is_active) "
                "VALUES (:eid, :aid, true)"
            ),
            {"eid": e_id, "aid": attempt_id},
        )
        db_session.flush()
        return _valid_llm_response([m1])

    llm: FakeLLMClient = app.state.llm_client
    llm.queue_response(response_inserting_race)

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 409, f"Expected 409, got {resp.status_code}"
    assert resp.status_code != 500

    # Exactly one active path (the race-inserted one)
    active_count = db_session.execute(
        text("SELECT count(*) FROM learner_paths WHERE enrollment_id = :eid AND is_active = true"),
        {"eid": e_id},
    ).scalar_one()
    assert active_count == 1


# ---------------------------------------------------------------------------
# Test 12: Welcome row created once; second generate (via another enrollment) does not duplicate
# ---------------------------------------------------------------------------

def test_welcome_row_created_once(client, db_session, app):
    _, admin_user = _register_admin(client, name="Org12p", email="a-12p@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-12p@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    m1 = _add_module(db_session, course_id, order_index=1)
    e_id = _enroll(db_session, org_id, l.id, course_id)
    _make_attempt(db_session, e_id, assessment_id)

    llm: FakeLLMClient = app.state.llm_client
    llm.set_responses([_valid_llm_response([m1])])

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201

    # Verify exactly one welcome row
    count = db_session.execute(
        text(
            "SELECT count(*) FROM email_logs "
            "WHERE enrollment_id = :eid AND email_type = 'welcome'"
        ),
        {"eid": e_id},
    ).scalar_one()
    assert count == 1

    # Directly insert a second path and attempt re-insert of welcome row
    # (simulate what regenerate would do — calls insert_welcome_email_once again)
    from backend.repositories.path_repository import PathRepository
    path_repo = PathRepository(db_session)
    path_repo.insert_welcome_email_once(
        organization_id=org_id,
        user_id=l.id,
        enrollment_id=e_id,
        course_title="Course",
        path_fallback=False,
        now=datetime.now(timezone.utc),
    )
    db_session.flush()

    # Still exactly one
    count_after = db_session.execute(
        text(
            "SELECT count(*) FROM email_logs "
            "WHERE enrollment_id = :eid AND email_type = 'welcome'"
        ),
        {"eid": e_id},
    ).scalar_one()
    assert count_after == 1


# ---------------------------------------------------------------------------
# Test 13: GET path response correctness and forbidden fields
# ---------------------------------------------------------------------------

def test_get_path_response(client, db_session, app):
    _, admin_user = _register_admin(client, name="Org13p", email="a-13p@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-13p@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    m1 = _add_module(db_session, course_id, order_index=1, skill_tag="python",
                     title="M1", content_url="http://vid/1")
    m2 = _add_module(db_session, course_id, order_index=2, skill_tag="sql",
                     title="M2", content_url="http://vid/2")
    e_id = _enroll(db_session, org_id, l.id, course_id)
    _make_attempt(db_session, e_id, assessment_id, skill_scores={"python": 90, "sql": 40})

    llm: FakeLLMClient = app.state.llm_client
    # sql score 40 < threshold 80, python score 90 >= threshold 80 → m1 may be skipped
    llm.set_responses([
        LLMPathOutput(items=[
            LLMPathItemOutput(module_id=m2, position=1, skip=False, reason="Weak sql skill"),
            LLMPathItemOutput(module_id=m1, position=None, skip=True, reason="High python score"),
        ])
    ])

    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201

    # GET path
    resp = client.get(_get_url(e_id), headers=_auth(lt))
    assert resp.status_code == 200
    body = resp.json()
    raw = resp.text

    # Forbidden fields
    for forbidden in ["llm_model", "latency_ms", "raw_response", "attempt_id",
                      "organization_id", "user_id", "content_text", "transcript"]:
        assert forbidden not in raw, f"GET path leaks {forbidden!r}"

    # Items ordering: non-skipped first by position, then skipped
    items = body["items"]
    assert len(items) == 2
    placed = [i for i in items if not i["is_skipped"]]
    skipped = [i for i in items if i["is_skipped"]]
    assert len(placed) == 1
    assert len(skipped) == 1
    assert placed[0]["position"] == 1
    assert skipped[0]["position"] is None

    # video_url present
    for item in items:
        assert "video_url" in item
        assert item["video_url"] is not None

    # 404 when no active path
    _, admin_user2 = _register_admin(client, name="Org13p2", email="a-13p2@p.com")
    org_id2 = admin_user2["organization_id"]
    lt2, l2 = _make_learner(db_session, org_id2, email="l-13p2@p.com")
    course_id2 = _make_published_course(db_session, org_id2)
    _make_assessment(db_session, course_id2)
    _add_module(db_session, course_id2)
    e_id2 = _enroll(db_session, org_id2, l2.id, course_id2)
    resp404 = client.get(_get_url(e_id2), headers=_auth(lt2))
    assert resp404.status_code == 404


# ---------------------------------------------------------------------------
# Test 14: has_active_path on enrollment list and detail
# ---------------------------------------------------------------------------

def test_has_active_path_enrollment_endpoints(client, db_session, app):
    _, admin_user = _register_admin(client, name="Org14p", email="a-14p@p.com")
    org_id = admin_user["organization_id"]
    lt, l = _make_learner(db_session, org_id, email="l-14p@p.com")
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    m1 = _add_module(db_session, course_id, order_index=1)
    e_id = _enroll(db_session, org_id, l.id, course_id)

    # Before generating: has_active_path should be false
    list_resp = client.get("/learner/enrollments", headers=_auth(lt))
    assert list_resp.status_code == 200
    item = list_resp.json()["items"][0]
    assert item["has_active_path"] is False

    detail_resp = client.get(f"/learner/enrollments/{e_id}", headers=_auth(lt))
    assert detail_resp.status_code == 200
    assert detail_resp.json()["has_active_path"] is False

    # Submit assessment
    _make_attempt(db_session, e_id, assessment_id)

    # Generate path
    llm: FakeLLMClient = app.state.llm_client
    llm.set_responses([_valid_llm_response([m1])])
    resp = client.post(_generate_url(e_id), headers=_auth(lt))
    assert resp.status_code == 201

    # After generating: has_active_path should be true
    list_resp = client.get("/learner/enrollments", headers=_auth(lt))
    assert list_resp.status_code == 200
    item = list_resp.json()["items"][0]
    assert item["has_active_path"] is True

    detail_resp = client.get(f"/learner/enrollments/{e_id}", headers=_auth(lt))
    assert detail_resp.status_code == 200
    assert detail_resp.json()["has_active_path"] is True
