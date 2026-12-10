"""Progress tracking tests — Phase 2 (complete, enrollment completion, regeneration)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from backend.models.learner_path import LearnerPath
from backend.models.learner_path_item import LearnerPathItem
from backend.models.progress_event import ProgressEvent
from tests.test_progress_phase1 import _auth, _seed_course_with_path, _seed_org_and_users


# Auth, tenancy, and skipped module checks for POST .../complete
def test_complete_auth_tenancy_and_skipped(client, db_session):
    org_a, admin_a, admin_token, learner_a, learner_a_token = _seed_org_and_users(
        db_session, slug="org-a", email_prefix="a"
    )
    _, modules, enrollment_a, _ = _seed_course_with_path(
        db_session,
        org_id=org_a.id,
        admin_id=admin_a.id,
        learner_id=learner_a.id,
        module_count=3,
        skip_last=True,
    )
    _, _, _, _, learner_b_token = _seed_org_and_users(
        db_session, slug="org-b", email_prefix="b"
    )
    db_session.commit()

    url = f"/learner/enrollments/{enrollment_a.id}/modules/{modules[0].id}/complete"
    assert client.post(url).status_code == 401
    assert client.post(url, headers=_auth(admin_token)).status_code == 403
    assert client.post(url, headers=_auth(learner_b_token)).status_code == 404

    skipped_url = (
        f"/learner/enrollments/{enrollment_a.id}/modules/{modules[-1].id}/complete"
    )
    r_skip = client.post(skipped_url, headers=_auth(learner_a_token))
    assert r_skip.status_code == 409
    assert r_skip.json()["detail"] == "This module is skipped in your path"


# 7. Complete inserts started (if missing) + completed, is idempotent, updates percent & next_module_id
def test_complete_module_idempotent_and_out_of_order(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=3,
    )

    # Complete module 2 first (out-of-order, without calling start first)
    r1 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[1].id}/complete",
        headers=_auth(learner_token),
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["status"] == "active"
    assert d1["completed_count"] == 1
    assert d1["total_count"] == 3
    assert d1["completion_percent"] == 33
    assert d1["next_module_id"] == modules[0].id
    assert d1["items"][1]["status"] == "completed"
    first_started_at = d1["items"][1]["started_at"]
    first_completed_at = d1["items"][1]["completed_at"]
    assert first_started_at is not None
    assert first_completed_at is not None

    # Repeat complete -> idempotent, no new rows, timestamps unchanged
    r2 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[1].id}/complete",
        headers=_auth(learner_token),
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["items"][1]["started_at"] == first_started_at
    assert d2["items"][1]["completed_at"] == first_completed_at

    events = (
        db_session.execute(
            select(ProgressEvent).where(ProgressEvent.enrollment_id == enrollment.id)
        )
        .scalars()
        .all()
    )
    assert len(events) == 2
    assert {e.event_type for e in events} == {"started", "completed"}


# 10. Completing last non-skipped module completes enrollment; writes afterwards return 409
def test_completing_last_module_completes_enrollment(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=3,
        skip_last=True,
    )

    # Complete 1st of 2 non-skipped modules
    r1 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/complete",
        headers=_auth(learner_token),
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "active"
    assert r1.json()["completion_percent"] == 50
    assert r1.json()["next_module_id"] == modules[1].id

    # Complete 2nd (last) non-skipped module -> enrollment becomes completed
    r2 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[1].id}/complete",
        headers=_auth(learner_token),
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["status"] == "completed"
    assert d2["completion_percent"] == 100
    assert d2["next_module_id"] is None

    db_session.refresh(enrollment)
    assert enrollment.status == "completed"
    assert enrollment.completed_at is not None

    # Subsequent start and complete return 409 "Course already completed"
    for endpoint in ("start", "complete"):
        r_block = client.post(
            f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/{endpoint}",
            headers=_auth(learner_token),
        )
        assert r_block.status_code == 409
        assert r_block.json()["detail"] == "Course already completed"

    # GET progress still returns 100%
    r_get = client.get(
        f"/learner/enrollments/{enrollment.id}/progress",
        headers=_auth(learner_token),
    )
    assert r_get.status_code == 200
    assert r_get.json()["completion_percent"] == 100


# 11. Progress survives path regeneration; newly skipped module no longer counts
def test_progress_survives_path_regeneration(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, old_path = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=3,
    )

    # Complete modules 1 and 2
    assert (
        client.post(
            f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/complete",
            headers=_auth(learner_token),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/learner/enrollments/{enrollment.id}/modules/{modules[1].id}/complete",
            headers=_auth(learner_token),
        ).status_code
        == 200
    )

    # Create a new active path directly in DB where module 2 is skipped and module 1 & 3 are active
    old_path.is_active = False
    new_path = LearnerPath(
        enrollment_id=enrollment.id,
        attempt_id=old_path.attempt_id,
        is_active=True,
        fallback_used=False,
    )
    db_session.add(new_path)
    db_session.flush()
    db_session.add_all(
        [
            LearnerPathItem(
                path_id=new_path.id,
                module_id=modules[0].id,
                position=1,
                is_skipped=False,
            ),
            LearnerPathItem(
                path_id=new_path.id,
                module_id=modules[1].id,
                position=None,
                is_skipped=True,
            ),
            LearnerPathItem(
                path_id=new_path.id,
                module_id=modules[2].id,
                position=2,
                is_skipped=False,
            ),
        ]
    )
    db_session.commit()

    prog = client.get(
        f"/learner/enrollments/{enrollment.id}/progress",
        headers=_auth(learner_token),
    ).json()
    assert prog["total_count"] == 2
    assert prog["completed_count"] == 1
    assert prog["completion_percent"] == 50
    assert [it["module_id"] for it in prog["items"]] == [modules[0].id, modules[2].id]
    assert prog["items"][0]["status"] == "completed"
    assert prog["items"][1]["status"] == "not_started"


# 12 (complete part). Dropped enrollment reactivates on complete and clears dropped fields
def test_complete_reactivates_dropped_enrollment(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    _, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=2,
    )

    enrollment.status = "dropped"
    enrollment.dropped_at = datetime.now(timezone.utc) - timedelta(days=1)
    enrollment.dropped_module_id = modules[0].id
    db_session.commit()

    resp = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/complete",
        headers=_auth(learner_token),
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "active"

    db_session.refresh(enrollment)
    assert enrollment.status == "active"
    assert enrollment.dropped_at is None
    assert enrollment.dropped_module_id is None
