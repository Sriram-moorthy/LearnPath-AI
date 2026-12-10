"""Progress tracking tests — Phase 1 (read, start, completion_percent)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import event, select

from backend.auth.security import create_access_token, hash_password
from backend.models.assessment import Assessment
from backend.models.assessment_attempt import AssessmentAttempt
from backend.models.course import Course
from backend.models.enrollment import Enrollment
from backend.models.learner_path import LearnerPath
from backend.models.learner_path_item import LearnerPathItem
from backend.models.module import Module
from backend.models.organization import Organization
from backend.models.progress_event import ProgressEvent
from backend.models.user import User
from backend.repositories.progress_repository import compute_completion_percent


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _seed_org_and_users(db_session, *, slug="org-a", email_prefix="a"):
    org = Organization(name=f"Org {slug}", slug=slug)
    db_session.add(org)
    db_session.flush()

    admin = User(
        organization_id=org.id,
        user_name="Admin",
        email=f"{email_prefix}-admin@example.com",
        password_hash=hash_password("password12345"),
        role="admin",
        is_active=True,
    )
    learner = User(
        organization_id=org.id,
        user_name="Learner",
        email=f"{email_prefix}-learner@example.com",
        password_hash=hash_password("password12345"),
        role="learner",
        is_active=True,
    )
    db_session.add_all([admin, learner])
    db_session.flush()

    admin_token = create_access_token(
        user_id=admin.id, organization_id=org.id, role="admin"
    )
    learner_token = create_access_token(
        user_id=learner.id, organization_id=org.id, role="learner"
    )
    return org, admin, admin_token, learner, learner_token


def _seed_course_with_path(
    db_session,
    *,
    org_id: int,
    admin_id: int,
    learner_id: int,
    module_count: int = 3,
    skip_last: bool = False,
    status: str = "active",
):
    course = Course(
        organization_id=org_id,
        created_by=admin_id,
        title="Course",
        status="published",
    )
    db_session.add(course)
    db_session.flush()

    modules: list[Module] = []
    for i in range(1, module_count + 1):
        mod = Module(
            course_id=course.id,
            title=f"Module {i}",
            description=f"Description for module {i} topic.",
            content_type="video",
            content_url=f"https://example.com/v{i}.mp4",
            content_text=f"Secret transcript {i}",
            difficulty="beginner",
            skill_tag=f"skill-{i}",
            order_index=i,
        )
        modules.append(mod)
    db_session.add_all(modules)
    db_session.flush()

    onb = Assessment(
        course_id=course.id,
        ass_type="onboarding",
        title="Onboarding",
        status="published",
    )
    db_session.add(onb)
    db_session.flush()

    enrollment = Enrollment(
        organization_id=org_id,
        user_id=learner_id,
        course_id=course.id,
        status=status,
    )
    db_session.add(enrollment)
    db_session.flush()

    attempt = AssessmentAttempt(
        enrollment_id=enrollment.id,
        assessment_id=onb.id,
        total_score=50,
    )
    db_session.add(attempt)
    db_session.flush()

    path = LearnerPath(
        enrollment_id=enrollment.id,
        attempt_id=attempt.id,
        is_active=True,
        fallback_used=False,
        llm_model="fake-model",
        latency_ms=10,
        raw_response={"items": []},
    )
    db_session.add(path)
    db_session.flush()

    items: list[LearnerPathItem] = []
    for idx, mod in enumerate(modules, start=1):
        is_skipped = skip_last and idx == len(modules)
        items.append(
            LearnerPathItem(
                path_id=path.id,
                module_id=mod.id,
                position=None if is_skipped else idx,
                is_skipped=is_skipped,
                reason="Reason",
            )
        )
    db_session.add_all(items)
    db_session.commit()
    return course, modules, enrollment, path


# 1. Auth: no token -> 401, admin token -> 403
def test_progress_and_start_require_learner(client, db_session):
    org, admin, admin_token, learner, _ = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session, org_id=org.id, admin_id=admin.id, learner_id=learner.id
    )

    for method, path in [
        ("GET", f"/learner/enrollments/{enrollment.id}/progress"),
        ("POST", f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/start"),
    ]:
        assert client.request(method, path).status_code == 401
        assert (
            client.request(method, path, headers=_auth(admin_token)).status_code == 403
        )


# 2. Tenancy: another learner's enrollment (same or different org) -> 404
def test_progress_and_start_other_learner_returns_404(client, db_session):
    org_a, admin_a, _, learner_a, _ = _seed_org_and_users(
        db_session, slug="org-a", email_prefix="a"
    )
    _, modules, enrollment_a, _ = _seed_course_with_path(
        db_session, org_id=org_a.id, admin_id=admin_a.id, learner_id=learner_a.id
    )

    # Same org, different learner
    same_org_learner = User(
        organization_id=org_a.id,
        user_name="Other Learner",
        email="other-same@example.com",
        password_hash=hash_password("password12345"),
        role="learner",
        is_active=True,
    )
    db_session.add(same_org_learner)
    db_session.flush()
    same_org_token = create_access_token(
        user_id=same_org_learner.id, organization_id=org_a.id, role="learner"
    )

    # Different org learner
    _, _, _, _, other_org_token = _seed_org_and_users(
        db_session, slug="org-b", email_prefix="b"
    )
    db_session.commit()

    for tok in (same_org_token, other_org_token):
        assert (
            client.get(
                f"/learner/enrollments/{enrollment_a.id}/progress", headers=_auth(tok)
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/learner/enrollments/{enrollment_a.id}/modules/{modules[0].id}/start",
                headers=_auth(tok),
            ).status_code
            == 404
        )


# 3. Module of another course or unknown module -> 404; skipped module -> 409
def test_start_invalid_and_skipped_modules(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=3,
        skip_last=True,
    )

    # Another course's module
    other_course = Course(
        organization_id=org.id,
        created_by=admin.id,
        title="Other Course",
        status="published",
    )
    db_session.add(other_course)
    db_session.flush()
    other_mod = Module(
        course_id=other_course.id,
        title="Other Mod",
        description="Description for other module.",
        content_type="video",
        content_url="https://example.com/other.mp4",
        difficulty="beginner",
        skill_tag="other",
        order_index=1,
    )
    db_session.add(other_mod)
    db_session.commit()

    # Unknown module -> 404
    assert (
        client.post(
            f"/learner/enrollments/{enrollment.id}/modules/999999/start",
            headers=_auth(learner_token),
        ).status_code
        == 404
    )
    # Module from another course -> 404
    assert (
        client.post(
            f"/learner/enrollments/{enrollment.id}/modules/{other_mod.id}/start",
            headers=_auth(learner_token),
        ).status_code
        == 404
    )
    # Skipped module -> 409
    skipped_resp = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[-1].id}/start",
        headers=_auth(learner_token),
    )
    assert skipped_resp.status_code == 409
    assert skipped_resp.json()["detail"] == "This module is skipped in your path"


# 5. Fresh path progress, skipped excluded, no active path -> 404 on GET, 409 on start
def test_progress_fresh_path_and_no_active_path(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=3,
        skip_last=True,
    )

    resp = client.get(
        f"/learner/enrollments/{enrollment.id}/progress",
        headers=_auth(learner_token),
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["enrollment_id"] == enrollment.id
    assert data["status"] == "active"
    assert data["completion_percent"] == 0
    assert data["completed_count"] == 0
    assert data["total_count"] == 2
    assert data["next_module_id"] == modules[0].id
    assert [it["module_id"] for it in data["items"]] == [modules[0].id, modules[1].id]
    assert all(it["status"] == "not_started" for it in data["items"])

    # No active path (assessment_pending enrollment)
    c2 = Course(
        organization_id=org.id, created_by=admin.id, title="C2", status="published"
    )
    db_session.add(c2)
    db_session.flush()
    m2 = Module(
        course_id=c2.id,
        title="M2",
        description="Module 2 description.",
        content_type="video",
        content_url="https://example.com/m2.mp4",
        difficulty="beginner",
        skill_tag="sql",
        order_index=1,
    )
    db_session.add(m2)
    db_session.flush()
    pending_enr = Enrollment(
        organization_id=org.id,
        user_id=learner.id,
        course_id=c2.id,
        status="assessment_pending",
    )
    db_session.add(pending_enr)
    db_session.commit()

    assert (
        client.get(
            f"/learner/enrollments/{pending_enr.id}/progress",
            headers=_auth(learner_token),
        ).status_code
        == 404
    )
    start_pending = client.post(
        f"/learner/enrollments/{pending_enr.id}/modules/{m2.id}/start",
        headers=_auth(learner_token),
    )
    assert start_pending.status_code == 409
    assert start_pending.json()["detail"] == "Generate your path first"


# 6 & 22. Start is idempotent, keeps first occurred_at, moves last_activity_at, never updates/deletes progress_events
def test_start_idempotent_and_preserves_occurred_at(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session, org_id=org.id, admin_id=admin.id, learner_id=learner.id
    )

    old_activity = datetime.now(timezone.utc) - timedelta(days=2)
    enrollment.last_activity_at = old_activity
    db_session.commit()

    r1 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/start",
        headers=_auth(learner_token),
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["items"][0]["status"] == "in_progress"
    first_started_at = d1["items"][0]["started_at"]
    assert first_started_at is not None
    assert datetime.fromisoformat(d1["last_activity_at"]) > old_activity

    # Second start keeps the exact first occurred_at and creates no extra row
    r2 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/start",
        headers=_auth(learner_token),
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["items"][0]["started_at"] == first_started_at

    events = (
        db_session.execute(
            select(ProgressEvent).where(ProgressEvent.enrollment_id == enrollment.id)
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    assert events[0].event_type == "started"


# 8. Half-up percent rounding (1/3 -> 33, 2/3 -> 67, 1/8 -> 13)
def test_completion_percent_half_up_rounding(client, db_session):
    assert compute_completion_percent(1, 3) == 33
    assert compute_completion_percent(2, 3) == 67
    assert compute_completion_percent(1, 8) == 13
    assert compute_completion_percent(0, 0) == 0

    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=3,
    )
    db_session.add(
        ProgressEvent(
            enrollment_id=enrollment.id,
            module_id=modules[0].id,
            event_type="completed",
        )
    )
    db_session.commit()

    r1 = client.get(
        f"/learner/enrollments/{enrollment.id}/progress",
        headers=_auth(learner_token),
    ).json()
    assert r1["completion_percent"] == 33

    db_session.add(
        ProgressEvent(
            enrollment_id=enrollment.id,
            module_id=modules[1].id,
            event_type="completed",
        )
    )
    db_session.commit()

    r2 = client.get(
        f"/learner/enrollments/{enrollment.id}/progress",
        headers=_auth(learner_token),
    ).json()
    assert r2["completion_percent"] == 67


# 12 (start part). Dropped enrollment reactivates on start and clears dropped fields
def test_start_reactivates_dropped_enrollment(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session, org_id=org.id, admin_id=admin.id, learner_id=learner.id
    )

    enrollment.status = "dropped"
    enrollment.dropped_at = datetime.now(timezone.utc) - timedelta(days=1)
    enrollment.dropped_module_id = modules[0].id
    db_session.commit()

    resp = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/start",
        headers=_auth(learner_token),
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "active"

    db_session.refresh(enrollment)
    assert enrollment.status == "active"
    assert enrollment.dropped_at is None
    assert enrollment.dropped_module_id is None


# 13 & 14. Constant query count for progress (3 vs 12 modules) and completion_percent on enrollment endpoints
def test_constant_query_count_and_enrollment_completion_percent(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)

    _, mods_3, enr_3, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=3,
    )
    _, _, enr_12, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=12,
    )

    # Enrollment without active path
    c_no_path = Course(
        organization_id=org.id,
        created_by=admin.id,
        title="No Path",
        status="published",
    )
    db_session.add(c_no_path)
    db_session.flush()
    enr_no_path = Enrollment(
        organization_id=org.id,
        user_id=learner.id,
        course_id=c_no_path.id,
        status="assessment_pending",
    )
    db_session.add(enr_no_path)
    db_session.add(
        ProgressEvent(
            enrollment_id=enr_3.id,
            module_id=mods_3[0].id,
            event_type="completed",
        )
    )
    db_session.commit()

    # Check completion_percent on list and detail endpoints
    list_resp = client.get("/learner/enrollments", headers=_auth(learner_token))
    assert list_resp.status_code == 200
    by_id = {it["id"]: it for it in list_resp.json()["items"]}
    assert by_id[enr_3.id]["completion_percent"] == 33
    assert by_id[enr_12.id]["completion_percent"] == 0
    assert by_id[enr_no_path.id]["completion_percent"] is None

    detail_3 = client.get(
        f"/learner/enrollments/{enr_3.id}", headers=_auth(learner_token)
    ).json()
    assert detail_3["completion_percent"] == 33
    detail_none = client.get(
        f"/learner/enrollments/{enr_no_path.id}", headers=_auth(learner_token)
    ).json()
    assert detail_none["completion_percent"] is None

    # Test 14: Count SQL statements for GET progress with 3 modules vs 12 modules
    bind = db_session.get_bind()
    counts: list[int] = []

    def _count_queries(_conn, _cursor, _statement, _parameters, _context, _executemany):
        counts[-1] += 1

    event.listen(bind, "before_cursor_execute", _count_queries)
    try:
        counts.append(0)
        assert (
            client.get(
                f"/learner/enrollments/{enr_3.id}/progress", headers=_auth(learner_token)
            ).status_code
            == 200
        )
        counts.append(0)
        assert (
            client.get(
                f"/learner/enrollments/{enr_12.id}/progress", headers=_auth(learner_token)
            ).status_code
            == 200
        )
    finally:
        event.remove(bind, "before_cursor_execute", _count_queries)

    assert counts[0] == counts[1]


# 21 (progress parts). No sensitive or admin fields leaked in progress responses
def test_progress_responses_do_not_leak_sensitive_fields(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session, org_id=org.id, admin_id=admin.id, learner_id=learner.id
    )

    forbidden = [
        "correct_option",
        "organization_id",
        "user_id",
        "transcript",
        "content_text",
        "video_url",
        "llm_model",
        "latency_ms",
        "raw_response",
    ]

    for resp in [
        client.get(
            f"/learner/enrollments/{enrollment.id}/progress",
            headers=_auth(learner_token),
        ),
        client.post(
            f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/start",
            headers=_auth(learner_token),
        ),
    ]:
        assert resp.status_code == 200
        raw = resp.text
        for field in forbidden:
            assert field not in raw, f"Leaked {field!r} in {raw}"
