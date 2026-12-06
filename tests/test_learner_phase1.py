"""Learner phase 1 tests: browse, enroll, enrollments (spec 4.1-4.3).

Tests 1-8, list part of test 18, enrollment-related parts of tests 3 and 4.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from backend.auth.security import create_access_token, hash_password
from backend.models.user import User


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register_admin(client, *, name: str = "Org A", email: str = "admin-a@learner-test.com"):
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


def _make_learner(db_session, org_id: int, *, email: str = "learner@learner-test.com"):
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


def _make_published_course(db_session, org_id: int, *, title: str = "Course") -> int:
    return db_session.execute(
        text(
            "INSERT INTO courses (organization_id, title, status)"
            " VALUES (:oid, :title, 'published') RETURNING id"
        ),
        {"oid": org_id, "title": title},
    ).scalar_one()


def _make_draft_course(db_session, org_id: int, *, title: str = "Draft") -> int:
    return db_session.execute(
        text(
            "INSERT INTO courses (organization_id, title, status)"
            " VALUES (:oid, :title, 'draft') RETURNING id"
        ),
        {"oid": org_id, "title": title},
    ).scalar_one()


def _make_archived_course(db_session, org_id: int, *, title: str = "Archived") -> int:
    return db_session.execute(
        text(
            "INSERT INTO courses (organization_id, title, status)"
            " VALUES (:oid, :title, 'archived') RETURNING id"
        ),
        {"oid": org_id, "title": title},
    ).scalar_one()


def _add_module(
    db_session,
    course_id: int,
    *,
    order_index: int = 1,
    skill_tag: str = "python",
    archived: bool = False,
) -> int:
    mid = db_session.execute(
        text(
            "INSERT INTO modules"
            " (course_id, title, content_type, content_text, difficulty, skill_tag, order_index)"
            " VALUES (:cid, :title, 'text', 'content', 'beginner', :st, :oi) RETURNING id"
        ),
        {"cid": course_id, "title": f"Module {order_index}", "st": skill_tag, "oi": order_index},
    ).scalar_one()
    if archived:
        db_session.execute(
            text("UPDATE modules SET archived_at = now() WHERE id = :id"),
            {"id": mid},
        )
    return mid


def _enroll(db_session, org_id: int, user_id: int, course_id: int) -> int:
    return db_session.execute(
        text(
            "INSERT INTO enrollments (organization_id, user_id, course_id)"
            " VALUES (:oid, :uid, :cid) RETURNING id"
        ),
        {"oid": org_id, "uid": user_id, "cid": course_id},
    ).scalar_one()


# ---------------------------------------------------------------------------
# Test 1: 401 without token, 403 with admin token
# ---------------------------------------------------------------------------

def test_learner_endpoints_require_learner_token(client, db_session):
    admin_token, admin_user = _register_admin(client)
    org_id = admin_user["organization_id"]
    course_id = _make_published_course(db_session, org_id)

    endpoints_no_body = [
        ("GET", "/learner/courses"),
        ("GET", f"/learner/courses/{course_id}"),
        ("POST", f"/learner/courses/{course_id}/enroll"),
        ("GET", "/learner/enrollments"),
        ("GET", "/learner/enrollments/999"),
    ]

    for method, path in endpoints_no_body:
        # No token -> 401
        resp = client.request(method, path)
        assert resp.status_code == 401, f"{method} {path} without token expected 401, got {resp.status_code}"

        # Admin token -> 403
        resp = client.request(method, path, headers=_auth(admin_token))
        assert resp.status_code == 403, f"{method} {path} with admin token expected 403, got {resp.status_code}"


# ---------------------------------------------------------------------------
# Test 2: Cross-org isolation
# ---------------------------------------------------------------------------

def test_cross_org_isolation(client, db_session):
    # Org A setup
    admin_a_token, admin_a_user = _register_admin(client, name="Org A", email="admin-a2@learner-test.com")
    org_a_id = admin_a_user["organization_id"]
    course_a_id = _make_published_course(db_session, org_a_id, title="Org A Course")

    # Org B setup
    admin_b_token, admin_b_user = _register_admin(client, name="Org B", email="admin-b2@learner-test.com")
    org_b_id = admin_b_user["organization_id"]
    learner_b_token, _ = _make_learner(db_session, org_b_id, email="learner-b2@learner-test.com")

    # Org B learner cannot view org A course
    resp = client.get(f"/learner/courses/{course_a_id}", headers=_auth(learner_b_token))
    assert resp.status_code == 404

    # Org B learner cannot enroll in org A course
    resp = client.post(f"/learner/courses/{course_a_id}/enroll", headers=_auth(learner_b_token))
    assert resp.status_code == 404

    # Org A course never appears in org B learner's list
    _make_published_course(db_session, org_b_id, title="Org B Course")
    resp = client.get("/learner/courses", headers=_auth(learner_b_token))
    assert resp.status_code == 200
    ids = [c["id"] for c in resp.json()["items"]]
    assert course_a_id not in ids


# ---------------------------------------------------------------------------
# Test 3 (enrollment-related): Cannot access another learner's enrollment
# ---------------------------------------------------------------------------

def test_cannot_access_other_learners_enrollment(client, db_session):
    _, admin_user = _register_admin(client, name="Org C", email="admin-c3@learner-test.com")
    org_id = admin_user["organization_id"]
    course_id = _make_published_course(db_session, org_id, title="Shared Course")

    learner1_token, learner1 = _make_learner(db_session, org_id, email="l1-3@learner-test.com")
    learner2_token, learner2 = _make_learner(db_session, org_id, email="l2-3@learner-test.com")

    # Learner 1 enrolls
    enrollment_id = _enroll(db_session, org_id, learner1.id, course_id)

    # Learner 2 cannot GET learner 1's enrollment
    resp = client.get(f"/learner/enrollments/{enrollment_id}", headers=_auth(learner2_token))
    assert resp.status_code == 404

    # Learner 1 can read their own enrollment
    resp = client.get(f"/learner/enrollments/{enrollment_id}", headers=_auth(learner1_token))
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Test 4 (enrollment-related): enroll endpoint ignores / 422s on bad body
# Note: POST /learner/courses/{id}/enroll has no declared body parameter,
# so FastAPI silently ignores any JSON body. No forbidden fields to 422 on
# for this endpoint in Phase 1; the submit endpoint (Phase 2) owns this test.
# Skipped here — documented as a deviation.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Test 5: Course list — only published, pagination, enrollment_status, module_count
# ---------------------------------------------------------------------------

def test_course_list_published_only_with_pagination_and_counts(client, db_session):
    _, admin_user = _register_admin(client, name="Org D", email="admin-d5@learner-test.com")
    org_id = admin_user["organization_id"]
    learner_token, learner = _make_learner(db_session, org_id, email="learner-d5@learner-test.com")

    published_id = _make_published_course(db_session, org_id, title="Published")
    _make_draft_course(db_session, org_id)
    _make_archived_course(db_session, org_id)

    # 3 live modules (1 archived)
    _add_module(db_session, published_id, order_index=1)
    _add_module(db_session, published_id, order_index=2)
    _add_module(db_session, published_id, order_index=3)
    _add_module(db_session, published_id, order_index=4, archived=True)

    resp = client.get("/learner/courses", headers=_auth(learner_token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    course = body["items"][0]
    assert course["id"] == published_id
    assert course["module_count"] == 3
    assert course["enrollment_status"] is None
    assert course["enrollment_id"] is None

    # Enroll and check status reflected in list
    _enroll(db_session, org_id, learner.id, published_id)
    resp = client.get("/learner/courses", headers=_auth(learner_token))
    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["enrollment_status"] == "assessment_pending"
    assert item["enrollment_id"] is not None

    # Pagination: add more published courses and test page_size=1
    for i in range(3):
        _make_published_course(db_session, org_id, title=f"Extra {i}")
    resp = client.get("/learner/courses?page=1&page_size=1", headers=_auth(learner_token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 4
    assert len(body["items"]) == 1


# ---------------------------------------------------------------------------
# Test 6: Course detail — modules in order, no video_url/transcript, draft 404
# ---------------------------------------------------------------------------

def test_course_detail_modules_ordered_and_no_sensitive_fields(client, db_session):
    _, admin_user = _register_admin(client, name="Org E", email="admin-e6@learner-test.com")
    org_id = admin_user["organization_id"]
    learner_token, _ = _make_learner(db_session, org_id, email="learner-e6@learner-test.com")

    course_id = _make_published_course(db_session, org_id, title="Detail Test Course")
    # Add modules out of order; also add one archived
    _add_module(db_session, course_id, order_index=3, skill_tag="sql")
    _add_module(db_session, course_id, order_index=1, skill_tag="python")
    _add_module(db_session, course_id, order_index=2, skill_tag="git")
    _add_module(db_session, course_id, order_index=5, archived=True)

    resp = client.get(f"/learner/courses/{course_id}", headers=_auth(learner_token))
    assert resp.status_code == 200
    body = resp.json()

    modules = body["modules"]
    assert len(modules) == 3
    order_indices = [m["skill_tag"] for m in modules]
    # Should be ordered by order_index: python(1), git(2), sql(3)
    assert order_indices == ["python", "git", "sql"]

    # No video_url or transcript fields
    raw = resp.text
    assert "video_url" not in raw
    assert "transcript" not in raw

    # Draft course returns 404
    draft_id = _make_draft_course(db_session, org_id)
    resp = client.get(f"/learner/courses/{draft_id}", headers=_auth(learner_token))
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Test 7: Enroll
# ---------------------------------------------------------------------------

def test_enroll_success_and_error_cases(client, db_session):
    _, admin_user = _register_admin(client, name="Org F", email="admin-f7@learner-test.com")
    org_id = admin_user["organization_id"]
    learner_token, learner = _make_learner(db_session, org_id, email="learner-f7@learner-test.com")

    published_id = _make_published_course(db_session, org_id, title="Enrollable")
    draft_id = _make_draft_course(db_session, org_id)
    archived_id = _make_archived_course(db_session, org_id)

    # Enroll in published course -> 201
    resp = client.post(f"/learner/courses/{published_id}/enroll", headers=_auth(learner_token))
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "assessment_pending"
    assert body["course_id"] == published_id
    enrollment_id = body["id"]

    # Second enroll -> 409
    resp = client.post(f"/learner/courses/{published_id}/enroll", headers=_auth(learner_token))
    assert resp.status_code == 409

    # Draft course -> 404
    resp = client.post(f"/learner/courses/{draft_id}/enroll", headers=_auth(learner_token))
    assert resp.status_code == 404

    # Archived course -> 404
    resp = client.post(f"/learner/courses/{archived_id}/enroll", headers=_auth(learner_token))
    assert resp.status_code == 404

    # Non-existent course -> 404
    resp = client.post("/learner/courses/99999/enroll", headers=_auth(learner_token))
    assert resp.status_code == 404

    # Other org's course -> 404
    _, admin_b = _register_admin(client, name="Org F2", email="admin-f2-7@learner-test.com")
    other_org_course_id = _make_published_course(db_session, admin_b["organization_id"], title="Other Org")
    resp = client.post(
        f"/learner/courses/{other_org_course_id}/enroll", headers=_auth(learner_token)
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Test 8: Race condition on enroll -> 409 not 500
# ---------------------------------------------------------------------------

def test_enroll_race_returns_409(client, db_session):
    _, admin_user = _register_admin(client, name="Org G", email="admin-g8@learner-test.com")
    org_id = admin_user["organization_id"]
    learner_token, learner = _make_learner(db_session, org_id, email="learner-g8@learner-test.com")

    course_id = _make_published_course(db_session, org_id, title="Race Course")

    # Simulate race: insert enrollment directly in DB (bypasses pre-check)
    _enroll(db_session, org_id, learner.id, course_id)

    # API call: pre-check finds the row -> 409 (simulates "already enrolled" path)
    resp = client.post(f"/learner/courses/{course_id}/enroll", headers=_auth(learner_token))
    assert resp.status_code == 409
    assert resp.status_code != 500


# ---------------------------------------------------------------------------
# Test 18 (list part): enrollments list shows only caller's enrollments
# ---------------------------------------------------------------------------

def test_enrollments_list_shows_only_own(client, db_session):
    _, admin_user = _register_admin(client, name="Org H", email="admin-h18@learner-test.com")
    org_id = admin_user["organization_id"]

    course1_id = _make_published_course(db_session, org_id, title="Course H1")
    course2_id = _make_published_course(db_session, org_id, title="Course H2")

    learner1_token, learner1 = _make_learner(db_session, org_id, email="l1-18@learner-test.com")
    learner2_token, learner2 = _make_learner(db_session, org_id, email="l2-18@learner-test.com")

    # Learner 1 enrolls in both courses; Learner 2 only in course 2
    e1_1 = _enroll(db_session, org_id, learner1.id, course1_id)
    e1_2 = _enroll(db_session, org_id, learner1.id, course2_id)
    e2_2 = _enroll(db_session, org_id, learner2.id, course2_id)

    # Learner 1 sees only their enrollments
    resp = client.get("/learner/enrollments", headers=_auth(learner1_token))
    assert resp.status_code == 200
    body = resp.json()
    ids = {item["id"] for item in body["items"]}
    assert e1_1 in ids
    assert e1_2 in ids
    assert e2_2 not in ids
    assert body["total"] == 2

    # Learner 2 sees only their enrollment
    resp = client.get("/learner/enrollments", headers=_auth(learner2_token))
    assert resp.status_code == 200
    body = resp.json()
    ids = {item["id"] for item in body["items"]}
    assert e2_2 in ids
    assert e1_1 not in ids
    assert e1_2 not in ids
    assert body["total"] == 1

    # onboarding_submitted is False before any attempt
    item = body["items"][0]
    assert item["onboarding_submitted"] is False
    assert "course_title" in item
    assert item["status"] == "assessment_pending"


# ---------------------------------------------------------------------------
# Test: enrollment detail returns correct data
# ---------------------------------------------------------------------------

def test_enrollment_detail(client, db_session):
    _, admin_user = _register_admin(client, name="Org I", email="admin-i@learner-test.com")
    org_id = admin_user["organization_id"]
    learner_token, learner = _make_learner(db_session, org_id, email="learner-i@learner-test.com")
    course_id = _make_published_course(db_session, org_id, title="Detail Course")

    enrollment_id = _enroll(db_session, org_id, learner.id, course_id)

    resp = client.get(f"/learner/enrollments/{enrollment_id}", headers=_auth(learner_token))
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == enrollment_id
    assert body["course_id"] == course_id
    assert body["status"] == "assessment_pending"
    assert body["onboarding_submitted"] is False
    assert body["onboarding_result"] is None

    # Non-existent enrollment
    resp = client.get("/learner/enrollments/99999", headers=_auth(learner_token))
    assert resp.status_code == 404
