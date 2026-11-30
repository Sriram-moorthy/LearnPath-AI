"""Course and module tests (Phase 1: sections 8.1 to 8.13)."""

from __future__ import annotations

from sqlalchemy import select

from backend.auth.security import create_access_token, hash_password
from backend.models.course import Course
from backend.models.module import Module
from backend.models.user import User


def _register_admin(client, *, name="Org A", email="admin-a@example.com"):
    resp = client.post(
        "/auth/register-organization",
        json={
            "organization_name": name,
            "user_name": "Admin User",
            "email": email,
            "password": "password12345",
        },
    )
    assert resp.status_code == 201
    data = resp.json()
    return data["access_token"], data["user"]


def _make_learner_token(db_session, *, organization_id: int, email="learner@example.com"):
    user = User(
        organization_id=organization_id,
        user_name="Learner User",
        email=email,
        password_hash=hash_password("password12345"),
        role="learner",
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return create_access_token(
        user_id=user.id,
        organization_id=user.organization_id,
        role=user.role,
    )


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _module_payload(**overrides):
    base = {
        "title": "Intro to Python",
        "description": "Learn Python variables, types, and control flow.",
        "video_url": "https://example.com/videos/intro.mp4",
        "difficulty": "beginner",
        "skill_tag": "python",
        "duration_minutes": 15,
        "transcript": "Welcome to Python.",
    }
    base.update(overrides)
    return base


# 1. Authorization: no token -> 401, learner token -> 403
def test_courses_and_modules_require_admin(client, db_session):
    admin_token, admin_user = _register_admin(client)
    learner_token = _make_learner_token(
        db_session, organization_id=admin_user["organization_id"]
    )

    course_resp = client.post(
        "/courses",
        json={"title": "Course 1"},
        headers=_auth(admin_token),
    )
    assert course_resp.status_code == 201
    course_id = course_resp.json()["id"]

    endpoints = [
        ("POST", "/courses", {"title": "New Course"}),
        ("GET", "/courses", None),
        ("GET", f"/courses/{course_id}", None),
        ("PATCH", f"/courses/{course_id}", {"title": "Updated"}),
        ("POST", f"/courses/{course_id}/publish", None),
        ("POST", f"/courses/{course_id}/archive", None),
        ("POST", f"/courses/{course_id}/modules", _module_payload()),
        ("GET", f"/courses/{course_id}/modules", None),
        ("PUT", f"/courses/{course_id}/modules/order", {"module_ids": []}),
    ]

    for method, path, body in endpoints:
        unauth = client.request(method, path, json=body)
        assert unauth.status_code == 401, f"Expected 401 for {method} {path}"

        learner = client.request(method, path, json=body, headers=_auth(learner_token))
        assert learner.status_code == 403, f"Expected 403 for {method} {path}"


# 2. Tenancy: admin of org B gets 404 for org A's course and module
def test_cross_org_isolation_returns_404(client):
    token_a, _ = _register_admin(client, name="Org A", email="a@example.com")
    token_b, _ = _register_admin(client, name="Org B", email="b@example.com")

    c_resp = client.post(
        "/courses",
        json={"title": "Org A Course"},
        headers=_auth(token_a),
    )
    assert c_resp.status_code == 201
    course_id = c_resp.json()["id"]

    m_resp = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(),
        headers=_auth(token_a),
    )
    assert m_resp.status_code == 201
    module_id = m_resp.json()["id"]

    checks = [
        ("GET", f"/courses/{course_id}", None),
        ("PATCH", f"/courses/{course_id}", {"title": "Hijacked"}),
        ("POST", f"/courses/{course_id}/publish", None),
        ("POST", f"/courses/{course_id}/archive", None),
        ("POST", f"/courses/{course_id}/modules", _module_payload()),
        ("GET", f"/courses/{course_id}/modules", None),
        ("GET", f"/courses/{course_id}/modules/{module_id}", None),
        ("PATCH", f"/courses/{course_id}/modules/{module_id}", {"title": "Hijacked"}),
        ("DELETE", f"/courses/{course_id}/modules/{module_id}", None),
        ("PUT", f"/courses/{course_id}/modules/order", {"module_ids": [module_id]}),
    ]

    for method, path, body in checks:
        resp = client.request(method, path, json=body, headers=_auth(token_b))
        assert resp.status_code == 404, f"Expected 404 for {method} {path}, got {resp.status_code}"


# 3. Extra/forbidden fields return 422
def test_forbidden_extra_fields_rejected(client):
    token, _ = _register_admin(client)

    for forbidden in ("organization_id", "status"):
        resp = client.post(
            "/courses",
            json={"title": "Course", forbidden: 999},
            headers=_auth(token),
        )
        assert resp.status_code == 422

    course_id = client.post(
        "/courses", json={"title": "Course"}, headers=_auth(token)
    ).json()["id"]

    for forbidden in ("organization_id", "status"):
        resp = client.patch(
            f"/courses/{course_id}",
            json={"title": "Course 2", forbidden: "published"},
            headers=_auth(token),
        )
        assert resp.status_code == 422

    for forbidden in ("organization_id", "course_id", "order_index", "content_type", "status"):
        payload = _module_payload()
        payload[forbidden] = 1
        resp = client.post(
            f"/courses/{course_id}/modules",
            json=payload,
            headers=_auth(token),
        )
        assert resp.status_code == 422

    module_id = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(),
        headers=_auth(token),
    ).json()["id"]

    for forbidden in ("organization_id", "course_id", "order_index", "content_type", "status"):
        resp = client.patch(
            f"/courses/{course_id}/modules/{module_id}",
            json={"title": "Updated", forbidden: 1},
            headers=_auth(token),
        )
        assert resp.status_code == 422


# 4. Create course & list pagination, org scoping, status filtering
def test_course_create_and_list(client):
    token_a, user_a = _register_admin(client, name="Org A", email="a@example.com")
    token_b, _ = _register_admin(client, name="Org B", email="b@example.com")

    # Org B course should not appear in Org A list
    client.post("/courses", json={"title": "Org B Course"}, headers=_auth(token_b))

    c1 = client.post(
        "/courses",
        json={"title": "Course 1", "description": "First"},
        headers=_auth(token_a),
    )
    assert c1.status_code == 201
    c1_data = c1.json()
    assert c1_data["status"] == "draft"
    assert c1_data["organization_id"] == user_a["organization_id"]
    assert c1_data["created_by"] == user_a["id"]

    # Add 2 modules (1 active, 1 archived) to c1 to verify module_count
    m1 = client.post(
        f"/courses/{c1_data['id']}/modules",
        json=_module_payload(title="M1"),
        headers=_auth(token_a),
    ).json()
    m2 = client.post(
        f"/courses/{c1_data['id']}/modules",
        json=_module_payload(title="M2"),
        headers=_auth(token_a),
    ).json()
    client.delete(
        f"/courses/{c1_data['id']}/modules/{m2['id']}",
        headers=_auth(token_a),
    )

    c2 = client.post("/courses", json={"title": "Course 2"}, headers=_auth(token_a)).json()
    c3 = client.post("/courses", json={"title": "Course 3"}, headers=_auth(token_a)).json()
    client.post(f"/courses/{c3['id']}/archive", headers=_auth(token_a))

    # Default list hides archived (only c1, c2)
    list_resp = client.get("/courses?page=1&page_size=1", headers=_auth(token_a))
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["total"] == 2
    assert body["page"] == 1
    assert body["page_size"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["id"] == c2["id"]

    page2 = client.get("/courses?page=2&page_size=1", headers=_auth(token_a)).json()
    assert len(page2["items"]) == 1
    assert page2["items"][0]["id"] == c1_data["id"]
    assert page2["items"][0]["module_count"] == 1

    # status=archived shows archived
    archived_resp = client.get("/courses?status=archived", headers=_auth(token_a))
    assert archived_resp.status_code == 200
    archived_body = archived_resp.json()
    assert archived_body["total"] == 1
    assert archived_body["items"][0]["id"] == c3["id"]


# 5. GET /courses/{id} returns ordered modules, summaries, publish_issues
def test_course_get_detail(client):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Detail Course"}, headers=_auth(token)
    ).json()["id"]

    # Empty course detail
    empty_detail = client.get(f"/courses/{course_id}", headers=_auth(token))
    assert empty_detail.status_code == 200
    empty_data = empty_detail.json()
    assert empty_data["modules"] == []
    assert empty_data["onboarding_assessment"] is None
    assert len(empty_data["publish_issues"]) >= 2

    m1 = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(title="First"),
        headers=_auth(token),
    ).json()
    m2 = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(title="Second"),
        headers=_auth(token),
    ).json()

    detail = client.get(f"/courses/{course_id}", headers=_auth(token))
    assert detail.status_code == 200
    data = detail.json()
    assert [m["id"] for m in data["modules"]] == [m1["id"], m2["id"]]
    assert all(m["quiz"] is None for m in data["modules"])
    assert data["onboarding_assessment"] is None
    assert data["publish_issues"] == ["Course must have an onboarding assessment."]


# 6. Patch works on draft and published courses, 409 on archived
def test_course_patch_states(client, db_session):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Original"}, headers=_auth(token)
    ).json()["id"]

    # Draft patch
    r1 = client.patch(
        f"/courses/{course_id}",
        json={"title": "Updated Draft", "description": "Desc"},
        headers=_auth(token),
    )
    assert r1.status_code == 200
    assert r1.json()["title"] == "Updated Draft"
    assert r1.json()["description"] == "Desc"

    # Published patch
    course = db_session.get(Course, course_id)
    course.status = "published"
    db_session.commit()

    r2 = client.patch(
        f"/courses/{course_id}",
        json={"title": "Updated Published"},
        headers=_auth(token),
    )
    assert r2.status_code == 200
    assert r2.json()["title"] == "Updated Published"

    # Archived -> 409
    client.post(f"/courses/{course_id}/archive", headers=_auth(token))
    r3 = client.patch(
        f"/courses/{course_id}",
        json={"title": "Should Fail"},
        headers=_auth(token),
    )
    assert r3.status_code == 409


# 7. Publish fails with 422 and issues when not ready (Phase 1 part)
def test_course_publish_validation_phase1(client, db_session):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Unready Course"}, headers=_auth(token)
    ).json()["id"]

    # No modules and no onboarding assessment
    r1 = client.post(f"/courses/{course_id}/publish", headers=_auth(token))
    assert r1.status_code == 422
    detail = r1.json()["detail"]
    assert detail["message"] == "Course is not ready to publish"
    assert len(detail["issues"]) >= 2

    # Add module, still no onboarding assessment
    client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(),
        headers=_auth(token),
    )
    r2 = client.post(f"/courses/{course_id}/publish", headers=_auth(token))
    assert r2.status_code == 422
    assert r2.json()["detail"]["issues"] == ["Course must have an onboarding assessment."]

    # Already published -> 409
    course = db_session.get(Course, course_id)
    course.status = "published"
    db_session.commit()
    r3 = client.post(f"/courses/{course_id}/publish", headers=_auth(token))
    assert r3.status_code == 409


# 8. Archive sets archived, second archive returns 409
def test_course_archive(client):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Archive Me"}, headers=_auth(token)
    ).json()["id"]

    r1 = client.post(f"/courses/{course_id}/archive", headers=_auth(token))
    assert r1.status_code == 204

    r2 = client.post(f"/courses/{course_id}/archive", headers=_auth(token))
    assert r2.status_code == 409


# 9. Module create: content_type='video', field mapping, skill_tag normalization, order_index
def test_module_create_mapping_and_ordering(client, db_session):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Python Course"}, headers=_auth(token)
    ).json()["id"]

    m1 = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(
            title="Module 1",
            skill_tag="  Python   Basics ",
            video_url="https://example.com/1.mp4",
            transcript="Transcript 1",
        ),
        headers=_auth(token),
    )
    assert m1.status_code == 201
    m1_data = m1.json()
    assert m1_data["content_type"] == "video"
    assert m1_data["video_url"] == "https://example.com/1.mp4"
    assert m1_data["transcript"] == "Transcript 1"
    assert m1_data["skill_tag"] == "python basics"
    assert m1_data["order_index"] == 1

    db_mod = db_session.execute(
        select(Module).where(Module.id == m1_data["id"])
    ).scalar_one()
    assert db_mod.content_type == "video"
    assert db_mod.content_url == "https://example.com/1.mp4"
    assert db_mod.content_text == "Transcript 1"
    assert db_mod.skill_tag == "python basics"

    m2 = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(title="Module 2"),
        headers=_auth(token),
    )
    m3 = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(title="Module 3"),
        headers=_auth(token),
    )
    assert m2.status_code == 201 and m2.json()["order_index"] == 2
    assert m3.status_code == 201 and m3.json()["order_index"] == 3


# 10. Module validation: invalid video_url and too-short description return 422
def test_module_validation_errors(client):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Validation Course"}, headers=_auth(token)
    ).json()["id"]

    bad_urls = [
        "ftp://example.com/video.mp4",
        "example.com/video.mp4",
        "https://example.com/" + ("a" * 2040),
    ]
    for bad_url in bad_urls:
        resp = client.post(
            f"/courses/{course_id}/modules",
            json=_module_payload(video_url=bad_url),
            headers=_auth(token),
        )
        assert resp.status_code == 422, f"Expected 422 for URL {bad_url[:40]}"

    short_desc = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(description="Too short"),
        headers=_auth(token),
    )
    assert short_desc.status_code == 422


# 11. Archiving a module sets archived_at, hides it, keeps order_index, next gets max+1
def test_module_archive_preserves_order_index(client, db_session):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Archive Mod Course"}, headers=_auth(token)
    ).json()["id"]

    m1 = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(title="M1"),
        headers=_auth(token),
    ).json()
    m2 = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(title="M2"),
        headers=_auth(token),
    ).json()

    del_resp = client.delete(
        f"/courses/{course_id}/modules/{m2['id']}",
        headers=_auth(token),
    )
    assert del_resp.status_code == 204

    # Hidden from list and get
    list_resp = client.get(f"/courses/{course_id}/modules", headers=_auth(token))
    assert list_resp.status_code == 200
    assert [m["id"] for m in list_resp.json()] == [m1["id"]]

    get_resp = client.get(
        f"/courses/{course_id}/modules/{m2['id']}", headers=_auth(token)
    )
    assert get_resp.status_code == 404

    # Archived module keeps order_index = 2 in DB
    db_m2 = db_session.get(Module, m2["id"])
    assert db_m2.archived_at is not None
    assert db_m2.order_index == 2

    # Next module gets max+1 = 3
    m3 = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(title="M3"),
        headers=_auth(token),
    ).json()
    assert m3["order_index"] == 3


# 12. Reorder sets new order, 422 on wrong id sets, works with archived modules
def test_module_reorder(client):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Reorder Course"}, headers=_auth(token)
    ).json()["id"]

    m1 = client.post(
        f"/courses/{course_id}/modules", json=_module_payload(title="M1"), headers=_auth(token)
    ).json()
    m2 = client.post(
        f"/courses/{course_id}/modules", json=_module_payload(title="M2"), headers=_auth(token)
    ).json()
    m3 = client.post(
        f"/courses/{course_id}/modules", json=_module_payload(title="M3"), headers=_auth(token)
    ).json()

    # Archive m2 so active are [m1, m3]
    client.delete(f"/courses/{course_id}/modules/{m2['id']}", headers=_auth(token))

    # Wrong id sets -> 422
    bad_sets = [
        [m1["id"]],  # missing m3
        [m1["id"], m3["id"], 999999],  # extra
        [m1["id"], m1["id"]],  # duplicated
        [m1["id"], m2["id"], m3["id"]],  # includes archived
    ]
    for bad_ids in bad_sets:
        r = client.put(
            f"/courses/{course_id}/modules/order",
            json={"module_ids": bad_ids},
            headers=_auth(token),
        )
        assert r.status_code == 422

    # Valid reorder [m3, m1]
    ok = client.put(
        f"/courses/{course_id}/modules/order",
        json={"module_ids": [m3["id"], m1["id"]]},
        headers=_auth(token),
    )
    assert ok.status_code == 200
    ordered = ok.json()
    assert [m["id"] for m in ordered] == [m3["id"], m1["id"]]
    assert ordered[0]["order_index"] < ordered[1]["order_index"]

    # Subsequent GET reflects the new order
    listed = client.get(f"/courses/{course_id}/modules", headers=_auth(token)).json()
    assert [m["id"] for m in listed] == [m3["id"], m1["id"]]


# 13. Changing skill_tag works on draft course, returns 409 on published course
def test_module_skill_tag_update_by_course_status(client, db_session):
    token, _ = _register_admin(client)
    course_id = client.post(
        "/courses", json={"title": "Skill Tag Course"}, headers=_auth(token)
    ).json()["id"]
    module_id = client.post(
        f"/courses/{course_id}/modules",
        json=_module_payload(skill_tag="python"),
        headers=_auth(token),
    ).json()["id"]

    # Draft -> allowed and normalized
    r1 = client.patch(
        f"/courses/{course_id}/modules/{module_id}",
        json={"skill_tag": "  Data   Structures "},
        headers=_auth(token),
    )
    assert r1.status_code == 200
    assert r1.json()["skill_tag"] == "data structures"

    # Published -> 409 for skill_tag, but other fields still work
    course = db_session.get(Course, course_id)
    course.status = "published"
    db_session.commit()

    r2 = client.patch(
        f"/courses/{course_id}/modules/{module_id}",
        json={"skill_tag": "algorithms"},
        headers=_auth(token),
    )
    assert r2.status_code == 409

    r3 = client.patch(
        f"/courses/{course_id}/modules/{module_id}",
        json={"title": "Updated Title"},
        headers=_auth(token),
    )
    assert r3.status_code == 200
    assert r3.json()["title"] == "Updated Title"
