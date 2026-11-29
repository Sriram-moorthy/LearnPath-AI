"""Schema tests required by docs/db-design.md section 7.

Each test corresponds to one numbered requirement. The tests run against a real
PostgreSQL database with the schema created via ``alembic upgrade head``.
"""

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.conftest import (
    make_assessment,
    make_attempt,
    make_course,
    make_enrollment,
    make_invitation,
    make_module,
    make_org,
    make_path,
    make_user,
)


# ---------------------------------------------------------------------------
# 1. Unique email (case-insensitive)
# ---------------------------------------------------------------------------

def test_unique_email_case_insensitive(conn):
    """Registering two users with the same email (including different casing)
    fails."""
    org_id = make_org(conn)
    make_user(conn, org_id, email="alice@example.com")

    # Exact duplicate
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_user(conn, org_id, email="alice@example.com")

    # Different casing — rejected by ck_users_email_lowercase
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_user(conn, org_id, email="Alice@Example.COM")


# ---------------------------------------------------------------------------
# 2. One onboarding per course, one quiz per module
# ---------------------------------------------------------------------------

def test_one_onboarding_per_course_one_quiz_per_module(conn):
    org_id = make_org(conn)
    course_id = make_course(conn, org_id)
    m_id = make_module(conn, course_id, 1)

    make_assessment(conn, course_id, "onboarding", title="Onboarding 1")

    # Second onboarding for the same course
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_assessment(conn, course_id, "onboarding", title="Onboarding 2")

    make_assessment(conn, course_id, "module_quiz", module_id=m_id, title="Quiz 1")

    # Second quiz for the same module
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_assessment(
                conn, course_id, "module_quiz", module_id=m_id, title="Quiz 2"
            )


# ---------------------------------------------------------------------------
# 3. Assessment type ↔ module_id consistency
# ---------------------------------------------------------------------------

def test_assessment_type_module_consistency(conn):
    org_id = make_org(conn)
    course_id = make_course(conn, org_id)
    m_id = make_module(conn, course_id, 1)

    # Onboarding with a module_id → fails
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_assessment(
                conn, course_id, "onboarding", module_id=m_id, title="Bad"
            )

    # module_quiz without module_id → fails
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_assessment(conn, course_id, "module_quiz", module_id=None, title="Bad")


# ---------------------------------------------------------------------------
# 4. Composite FK: quiz module must belong to assessment's course
# ---------------------------------------------------------------------------

def test_composite_fk_assessment_module_course(conn):
    org_id = make_org(conn)
    course_a = make_course(conn, org_id, title="Course A")
    course_b = make_course(conn, org_id, title="Course B")
    mod_b = make_module(conn, course_b, 1)

    # Quiz on course_a referencing a module from course_b
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_assessment(
                conn, course_a, "module_quiz", module_id=mod_b, title="Cross-course"
            )


# ---------------------------------------------------------------------------
# 5. Deferrable order_index
# ---------------------------------------------------------------------------

def test_deferrable_order_index(conn):
    """Swapping two modules' order_index inside one transaction succeeds.
    Two modules with the same order_index committed together fails."""
    org_id = make_org(conn)
    course_id = make_course(conn, org_id)
    m1 = make_module(conn, course_id, 1)
    m2 = make_module(conn, course_id, 2)

    # Swap succeeds — deferred constraint allows temporary duplicates
    conn.execute(
        text("UPDATE modules SET order_index = 2 WHERE id = :id"), {"id": m1}
    )
    conn.execute(
        text("UPDATE modules SET order_index = 1 WHERE id = :id"), {"id": m2}
    )
    conn.execute(text("SET CONSTRAINTS uq_modules_course_order IMMEDIATE"))

    # Duplicate order_index fails when constraint is forced immediate
    conn.execute(text("SET CONSTRAINTS uq_modules_course_order DEFERRED"))
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text("UPDATE modules SET order_index = 1 WHERE id = :id"), {"id": m1}
            )
            conn.execute(text("SET CONSTRAINTS uq_modules_course_order IMMEDIATE"))


# ---------------------------------------------------------------------------
# 6. Content CHECK
# ---------------------------------------------------------------------------

def test_content_check(conn):
    org_id = make_org(conn)
    course_id = make_course(conn, org_id)

    # video without content_url
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_module(
                conn, course_id, 1,
                content_type="video", content_url=None, content_text=None,
            )

    # text without content_text
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_module(
                conn, course_id, 2,
                content_type="text", content_text=None,
            )


# ---------------------------------------------------------------------------
# 7. skill_tag normalisation CHECK
# ---------------------------------------------------------------------------

def test_skill_tag_normalized(conn):
    org_id = make_org(conn)
    course_id = make_course(conn, org_id)

    # Uppercase
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_module(conn, course_id, 1, skill_tag="Python")

    # Leading/trailing spaces
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_module(conn, course_id, 2, skill_tag=" python ")


# ---------------------------------------------------------------------------
# 8. Unique enrollment per user+course
# ---------------------------------------------------------------------------

def test_unique_enrollment(conn):
    org_id = make_org(conn)
    user_id = make_user(conn, org_id)
    course_id = make_course(conn, org_id)
    make_enrollment(conn, org_id, user_id, course_id)

    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_enrollment(conn, org_id, user_id, course_id)


# ---------------------------------------------------------------------------
# 9. Dropped consistency CHECK
# ---------------------------------------------------------------------------

def test_dropped_consistency(conn):
    org_id = make_org(conn)
    user_id = make_user(conn, org_id)
    course_id = make_course(conn, org_id)

    # status='dropped' without dropped_at
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO enrollments "
                    "(organization_id, user_id, course_id, status) "
                    "VALUES (:oid, :uid, :cid, 'dropped')"
                ),
                {"oid": org_id, "uid": user_id, "cid": course_id},
            )

    # dropped_at set but status is not 'dropped'
    user_id2 = make_user(conn, org_id, email="u2@test.com")
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO enrollments "
                    "(organization_id, user_id, course_id, status, dropped_at) "
                    "VALUES (:oid, :uid, :cid, 'active', now())"
                ),
                {"oid": org_id, "uid": user_id2, "cid": course_id},
            )


# ---------------------------------------------------------------------------
# 10. One active learner_path per enrollment
# ---------------------------------------------------------------------------

def test_one_active_path(conn):
    org_id = make_org(conn)
    user_id = make_user(conn, org_id)
    course_id = make_course(conn, org_id)
    e_id = make_enrollment(conn, org_id, user_id, course_id)
    a_id = make_assessment(conn, course_id)
    att_id = make_attempt(conn, e_id, a_id)

    make_path(conn, e_id, att_id, is_active=True)

    # Second active path for the same enrollment
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_path(conn, e_id, att_id, is_active=True)

    # Deactivate the first, then a new active path succeeds
    conn.execute(
        text("UPDATE learner_paths SET is_active = false WHERE enrollment_id = :eid"),
        {"eid": e_id},
    )
    make_path(conn, e_id, att_id, is_active=True)


# ---------------------------------------------------------------------------
# 11. Path item skip/position constraints
# ---------------------------------------------------------------------------

def test_path_item_skip_position(conn):
    org_id = make_org(conn)
    user_id = make_user(conn, org_id)
    course_id = make_course(conn, org_id)
    m1 = make_module(conn, course_id, 1)
    m2 = make_module(conn, course_id, 2)
    m3 = make_module(conn, course_id, 3)
    e_id = make_enrollment(conn, org_id, user_id, course_id)
    a_id = make_assessment(conn, course_id)
    att_id = make_attempt(conn, e_id, a_id)
    path_id = make_path(conn, e_id, att_id)

    # Skipped item WITH a position → fails
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO learner_path_items "
                    "(path_id, module_id, position, is_skipped) "
                    "VALUES (:pid, :mid, 1, true)"
                ),
                {"pid": path_id, "mid": m1},
            )

    # Non-skipped item WITHOUT a position → fails
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO learner_path_items "
                    "(path_id, module_id, position, is_skipped) "
                    "VALUES (:pid, :mid, NULL, false)"
                ),
                {"pid": path_id, "mid": m1},
            )

    # Two items with the same position → fails
    conn.execute(
        text(
            "INSERT INTO learner_path_items "
            "(path_id, module_id, position, is_skipped) "
            "VALUES (:pid, :mid, 1, false)"
        ),
        {"pid": path_id, "mid": m1},
    )
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO learner_path_items "
                    "(path_id, module_id, position, is_skipped) "
                    "VALUES (:pid, :mid, 1, false)"
                ),
                {"pid": path_id, "mid": m2},
            )


# ---------------------------------------------------------------------------
# 12. Progress events idempotent insert
# ---------------------------------------------------------------------------

def test_progress_events_idempotent(conn):
    org_id = make_org(conn)
    user_id = make_user(conn, org_id)
    course_id = make_course(conn, org_id)
    m_id = make_module(conn, course_id, 1)
    e_id = make_enrollment(conn, org_id, user_id, course_id)

    for _ in range(2):
        conn.execute(
            text(
                "INSERT INTO progress_events (enrollment_id, module_id, event_type) "
                "VALUES (:eid, :mid, 'started') "
                "ON CONFLICT DO NOTHING"
            ),
            {"eid": e_id, "mid": m_id},
        )

    count = conn.execute(
        text(
            "SELECT count(*) FROM progress_events "
            "WHERE enrollment_id = :eid AND module_id = :mid"
        ),
        {"eid": e_id, "mid": m_id},
    ).scalar_one()
    assert count == 1


# ---------------------------------------------------------------------------
# 13. Email log constraints
# ---------------------------------------------------------------------------

def test_email_log_constraints(conn):
    org_id = make_org(conn)
    user_id = make_user(conn, org_id)
    course_id = make_course(conn, org_id)
    e_id = make_enrollment(conn, org_id, user_id, course_id)

    # Two weekly_summary with the same (user_id, email_type, scheduled_for)
    conn.execute(
        text(
            "INSERT INTO email_logs "
            "(organization_id, user_id, email_type, scheduled_for) "
            "VALUES (:oid, :uid, 'weekly_summary', '2026-11-24 03:30:00+00')"
        ),
        {"oid": org_id, "uid": user_id},
    )
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO email_logs "
                    "(organization_id, user_id, email_type, scheduled_for) "
                    "VALUES (:oid, :uid, 'weekly_summary', '2026-11-24 03:30:00+00')"
                ),
                {"oid": org_id, "uid": user_id},
            )

    # Two welcome emails for the same enrollment
    conn.execute(
        text(
            "INSERT INTO email_logs "
            "(organization_id, user_id, enrollment_id, email_type, scheduled_for) "
            "VALUES (:oid, :uid, :eid, 'welcome', now())"
        ),
        {"oid": org_id, "uid": user_id, "eid": e_id},
    )
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO email_logs "
                    "(organization_id, user_id, enrollment_id, email_type, scheduled_for) "
                    "VALUES (:oid, :uid, :eid, 'welcome', now() + interval '1 second')"
                ),
                {"oid": org_id, "uid": user_id, "eid": e_id},
            )

    # welcome without enrollment_id
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO email_logs "
                    "(organization_id, user_id, email_type, scheduled_for) "
                    "VALUES (:oid, :uid, 'welcome', now())"
                ),
                {"oid": org_id, "uid": user_id},
            )


# ---------------------------------------------------------------------------
# 14. CHECK-constrained varchar columns reject invalid values
# ---------------------------------------------------------------------------

def test_check_constrained_varchar_columns(conn):
    org_id = make_org(conn)
    user_id = make_user(conn, org_id)
    course_id = make_course(conn, org_id)
    m_id = make_module(conn, course_id, 1)
    e_id = make_enrollment(conn, org_id, user_id, course_id)
    a_id = make_assessment(conn, course_id)
    att_id = make_attempt(conn, e_id, a_id)

    # users.role
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_user(conn, org_id, email="bad_role@x.com", role="manager")

    # invitations.role
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO invitations "
                    "(organization_id, invited_by, user_name, email, role, "
                    "token_hash, expires_at) "
                    "VALUES (:oid, :uid, 'X', 'inv@x.com', 'superadmin', "
                    "'h1', now() + interval '7 days')"
                ),
                {"oid": org_id, "uid": user_id},
            )

    # courses.status
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO courses (organization_id, title, status) "
                    "VALUES (:oid, 'C', 'deleted')"
                ),
                {"oid": org_id},
            )

    # assessments.ass_type
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO assessments (course_id, ass_type, title) "
                    "VALUES (:cid, 'final_exam', 'A')"
                ),
                {"cid": course_id},
            )

    # assessments.status
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO assessments "
                    "(course_id, module_id, ass_type, title, status) "
                    "VALUES (:cid, :mid, 'module_quiz', 'A', 'active')"
                ),
                {"cid": course_id, "mid": m_id},
            )

    # enrollments.status
    user_id2 = make_user(conn, org_id, email="u2@x.com", role="learner")
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO enrollments "
                    "(organization_id, user_id, course_id, status) "
                    "VALUES (:oid, :uid, :cid, 'expired')"
                ),
                {"oid": org_id, "uid": user_id2, "cid": course_id},
            )

    # modules.content_type
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO modules "
                    "(course_id, title, content_type, content_text, "
                    "difficulty, skill_tag, order_index) "
                    "VALUES (:cid, 'M', 'audio', 'c', 'beginner', 'python', 99)"
                ),
                {"cid": course_id},
            )

    # modules.difficulty
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO modules "
                    "(course_id, title, content_type, content_text, "
                    "difficulty, skill_tag, order_index) "
                    "VALUES (:cid, 'M', 'text', 'c', 'expert', 'python', 98)"
                ),
                {"cid": course_id},
            )

    # progress_events.event_type
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO progress_events "
                    "(enrollment_id, module_id, event_type) "
                    "VALUES (:eid, :mid, 'paused')"
                ),
                {"eid": e_id, "mid": m_id},
            )

    # email_logs.email_type
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO email_logs "
                    "(organization_id, user_id, email_type, scheduled_for) "
                    "VALUES (:oid, :uid, 'notification', now())"
                ),
                {"oid": org_id, "uid": user_id},
            )

    # email_logs.status
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO email_logs "
                    "(organization_id, user_id, email_type, status, scheduled_for) "
                    "VALUES (:oid, :uid, 'weekly_summary', 'cancelled', now())"
                ),
                {"oid": org_id, "uid": user_id},
            )


# ---------------------------------------------------------------------------
# 15. Pending invitations: one per email
# ---------------------------------------------------------------------------

def test_pending_invitations_unique(conn):
    org_id = make_org(conn)
    admin_id = make_user(conn, org_id)
    make_invitation(conn, org_id, admin_id, email="bob@x.com", token_hash="t1")

    # Second pending invitation for the same email
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_invitation(conn, org_id, admin_id, email="bob@x.com", token_hash="t2")

    # After revoking the first, a new pending invitation succeeds
    conn.execute(
        text("UPDATE invitations SET revoked_at = now() WHERE token_hash = 't1'")
    )
    make_invitation(conn, org_id, admin_id, email="bob@x.com", token_hash="t3")


# ---------------------------------------------------------------------------
# 16. Invitation: used AND revoked forbidden; uppercase email forbidden
# ---------------------------------------------------------------------------

def test_invitation_used_and_revoked(conn):
    org_id = make_org(conn)
    admin_id = make_user(conn, org_id)

    # Both used_at and revoked_at set
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO invitations "
                    "(organization_id, invited_by, user_name, email, role, "
                    "token_hash, expires_at, used_at, revoked_at) "
                    "VALUES (:oid, :uid, 'X', 'x@x.com', 'learner', "
                    "'h_ur', now() + interval '7 days', now(), now())"
                ),
                {"oid": org_id, "uid": admin_id},
            )

    # Uppercase email
    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO invitations "
                    "(organization_id, invited_by, user_name, email, role, "
                    "token_hash, expires_at) "
                    "VALUES (:oid, :uid, 'X', 'Upper@X.com', 'learner', "
                    "'h_uc', now() + interval '7 days')"
                ),
                {"oid": org_id, "uid": admin_id},
            )


# ---------------------------------------------------------------------------
# 17. Unique invitation token_hash
# ---------------------------------------------------------------------------

def test_invitation_unique_token_hash(conn):
    org_id = make_org(conn)
    admin_id = make_user(conn, org_id)
    make_invitation(conn, org_id, admin_id, email="a@x.com", token_hash="dup")

    with pytest.raises(IntegrityError):
        with conn.begin_nested():
            make_invitation(
                conn, org_id, admin_id, email="b@x.com", token_hash="dup"
            )


# ---------------------------------------------------------------------------
# 18. Alembic downgrade + upgrade round-trip
# ---------------------------------------------------------------------------

def test_alembic_downgrade_upgrade(alembic_cfg, engine):
    """alembic downgrade base followed by alembic upgrade head succeeds."""
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")
