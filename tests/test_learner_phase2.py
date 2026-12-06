"""Learner phase 2 tests: assessment, scoring, submit, result.

Tests 3 (full), 4 (full), 9-19.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select, text
from unittest.mock import patch

from backend.auth.security import create_access_token, hash_password
from backend.learner.scoring import ScoringInput, compute_scores
from backend.models.assessment_attempt import AssessmentAttempt
from backend.models.user import User


# ---------------------------------------------------------------------------
# Shared helpers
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


def _make_published_course(db_session, org_id: int, *, title: str = "Course") -> int:
    return db_session.execute(
        text(
            "INSERT INTO courses (organization_id, title, status)"
            " VALUES (:oid, :title, 'published') RETURNING id"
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


def _add_module(db_session, course_id: int, *, order_index: int = 1, skill_tag: str = "python") -> int:
    return db_session.execute(
        text(
            "INSERT INTO modules (course_id, title, content_type, content_text,"
            " difficulty, skill_tag, order_index)"
            " VALUES (:cid, 'M', 'text', 'c', 'beginner', :st, :oi) RETURNING id"
        ),
        {"cid": course_id, "st": skill_tag, "oi": order_index},
    ).scalar_one()


def _make_assessment(db_session, course_id: int, *, status: str = "published", title: str = "Onboarding") -> int:
    return db_session.execute(
        text(
            "INSERT INTO assessments (course_id, ass_type, title, status)"
            " VALUES (:cid, 'onboarding', :title, :status) RETURNING id"
        ),
        {"cid": course_id, "title": title, "status": status},
    ).scalar_one()


def _add_question(
    db_session,
    assessment_id: int,
    *,
    correct_option: str = "A",
    skill_tag: str = "python",
    points: int = 1,
) -> int:
    options = '[{"key":"A","text":"opt A"},{"key":"B","text":"opt B"},{"key":"C","text":"opt C"},{"key":"D","text":"opt D"}]'
    return db_session.execute(
        text(
            "INSERT INTO questions (assessment_id, question_text, options, correct_option, skill_tag, points)"
            " VALUES (:aid, 'Q?', CAST(:opts AS jsonb), :co, :st, :pts) RETURNING id"
        ),
        {
            "aid": assessment_id,
            "opts": options,
            "co": correct_option,
            "st": skill_tag,
            "pts": points,
        },
    ).scalar_one()


def _enroll(db_session, org_id: int, user_id: int, course_id: int) -> int:
    return db_session.execute(
        text(
            "INSERT INTO enrollments (organization_id, user_id, course_id)"
            " VALUES (:oid, :uid, :cid) RETURNING id"
        ),
        {"oid": org_id, "uid": user_id, "cid": course_id},
    ).scalar_one()


def _setup_full(db_session, client, *, org_name: str, admin_email: str, learner_email: str):
    """Create org+admin, learner, published course+assessment+question, enrollment.
    Returns (learner_token, learner, course_id, assessment_id, question_id, enrollment_id).
    """
    _, admin_user = _register_admin(client, name=org_name, email=admin_email)
    org_id = admin_user["organization_id"]
    learner_token, learner = _make_learner(db_session, org_id, email=learner_email)
    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    q_id = _add_question(db_session, assessment_id, correct_option="A", skill_tag="python")
    enrollment_id = _enroll(db_session, org_id, learner.id, course_id)
    return learner_token, learner, course_id, assessment_id, q_id, enrollment_id


def _submit_url(enrollment_id: int) -> str:
    return f"/learner/enrollments/{enrollment_id}/onboarding-assessment/submit"


def _assessment_url(enrollment_id: int) -> str:
    return f"/learner/enrollments/{enrollment_id}/onboarding-assessment"


def _result_url(enrollment_id: int) -> str:
    return f"/learner/enrollments/{enrollment_id}/onboarding-result"


# ---------------------------------------------------------------------------
# Test 3 (full): cross-learner isolation for all Phase 2 endpoints
# ---------------------------------------------------------------------------

def test_cross_learner_isolation_all_endpoints(client, db_session):
    _, admin_user = _register_admin(client, name="Org3full", email="admin-3f@p2.com")
    org_id = admin_user["organization_id"]

    course_id = _make_published_course(db_session, org_id)
    assessment_id = _make_assessment(db_session, course_id)
    _add_question(db_session, assessment_id, correct_option="A")

    l1_token, l1 = _make_learner(db_session, org_id, email="l1-3f@p2.com")
    l2_token, l2 = _make_learner(db_session, org_id, email="l2-3f@p2.com")

    e1 = _enroll(db_session, org_id, l1.id, course_id)

    # Learner 2 cannot access learner 1's endpoints
    for method, path in [
        ("GET",  _assessment_url(e1)),
        ("POST", _submit_url(e1)),
        ("GET",  _result_url(e1)),
        ("GET",  f"/learner/enrollments/{e1}"),
    ]:
        resp = client.request(method, path, headers=_auth(l2_token), json={"answers": []})
        assert resp.status_code == 404, f"{method} {path} expected 404, got {resp.status_code}"

    # Learner 1 can access their own assessment endpoint
    resp = client.get(_assessment_url(e1), headers=_auth(l1_token))
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Test 4 (full): forbidden fields in submit body return 422
# ---------------------------------------------------------------------------

def test_submit_forbidden_fields_return_422(client, db_session):
    lt, _, _, _, q_id, e_id = _setup_full(
        db_session, client,
        org_name="Org4", admin_email="admin-4@p2.com", learner_email="l-4@p2.com",
    )
    valid_answers = [{"question_id": q_id, "selected_option": "A"}]

    # Top-level forbidden fields
    for field, value in [
        ("user_id", 1),
        ("organization_id", 1),
        ("enrollment_id", 1),
        ("total_score", 100),
        ("skill_scores", {}),
        ("passed", True),
    ]:
        resp = client.post(
            _submit_url(e_id),
            json={"answers": valid_answers, field: value},
            headers=_auth(lt),
        )
        assert resp.status_code == 422, f"Expected 422 for top-level {field}, got {resp.status_code}"

    # is_correct inside answer item
    resp = client.post(
        _submit_url(e_id),
        json={"answers": [{"question_id": q_id, "selected_option": "A", "is_correct": True}]},
        headers=_auth(lt),
    )
    assert resp.status_code == 422, "Expected 422 for is_correct in answer"

    # attempt_number at top level
    resp = client.post(
        _submit_url(e_id),
        json={"answers": valid_answers, "attempt_number": 1},
        headers=_auth(lt),
    )
    assert resp.status_code == 422

    # course_id at top level
    resp = client.post(
        _submit_url(e_id),
        json={"answers": valid_answers, "course_id": 1},
        headers=_auth(lt),
    )
    assert resp.status_code == 422

    # assessment_id at top level
    resp = client.post(
        _submit_url(e_id),
        json={"answers": valid_answers, "assessment_id": 1},
        headers=_auth(lt),
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Test 9: GET onboarding-assessment returns no sensitive fields
# ---------------------------------------------------------------------------

def test_onboarding_assessment_no_sensitive_fields(client, db_session):
    lt, _, _, _, q_id, e_id = _setup_full(
        db_session, client,
        org_name="Org9", admin_email="admin-9@p2.com", learner_email="l-9@p2.com",
    )

    resp = client.get(_assessment_url(e_id), headers=_auth(lt))
    assert resp.status_code == 200
    body = resp.json()

    assert "assessment_id" in body
    assert "title" in body
    assert "questions" in body
    assert len(body["questions"]) == 1

    q = body["questions"][0]
    assert "id" in q
    assert "question_text" in q
    assert "options" in q
    for opt in q["options"]:
        assert "key" in opt
        assert "text" in opt

    # Sensitive fields must not appear in raw JSON
    raw = resp.text
    assert "correct_option" not in raw
    assert "skill_tag" not in raw
    assert '"points"' not in raw


# ---------------------------------------------------------------------------
# Test 10: 409 conditions on GET onboarding-assessment
# ---------------------------------------------------------------------------

def test_onboarding_assessment_409_conditions(client, db_session):
    _, admin_user = _register_admin(client, name="Org10", email="admin-10@p2.com")
    org_id = admin_user["organization_id"]
    lt, learner = _make_learner(db_session, org_id, email="l-10@p2.com")

    # 1. Unpublished (draft) assessment -> 409
    course1_id = _make_published_course(db_session, org_id, title="C10a")
    ass1_id = _make_assessment(db_session, course1_id, status="draft")
    _add_question(db_session, ass1_id)
    e1 = _enroll(db_session, org_id, learner.id, course1_id)
    resp = client.get(_assessment_url(e1), headers=_auth(lt))
    assert resp.status_code == 409
    assert "not available" in resp.json()["detail"].lower()

    # 2. Course archived -> 409 (need separate enrollment per course/learner)
    lt2, learner2 = _make_learner(db_session, org_id, email="l-10b@p2.com")
    course2_id = _make_archived_course(db_session, org_id, title="C10b")
    ass2_id = _make_assessment(db_session, course2_id, status="published")
    _add_question(db_session, ass2_id)
    # Enroll directly (bypass published check used by the API)
    e2 = _enroll(db_session, org_id, learner2.id, course2_id)
    resp = client.get(_assessment_url(e2), headers=_auth(lt2))
    assert resp.status_code == 409

    # 3. Already submitted -> 409
    lt3, learner3 = _make_learner(db_session, org_id, email="l-10c@p2.com")
    course3_id = _make_published_course(db_session, org_id, title="C10c")
    ass3_id = _make_assessment(db_session, course3_id, status="published")
    q3 = _add_question(db_session, ass3_id)
    e3 = _enroll(db_session, org_id, learner3.id, course3_id)
    # Submit once
    resp = client.post(
        _submit_url(e3),
        json={"answers": [{"question_id": q3, "selected_option": "A"}]},
        headers=_auth(lt3),
    )
    assert resp.status_code == 201
    # GET now returns 409
    resp = client.get(_assessment_url(e3), headers=_auth(lt3))
    assert resp.status_code == 409
    assert "already submitted" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# Test 11: Scoring unit tests (pure function)
# ---------------------------------------------------------------------------

def test_scoring_all_correct():
    qs = [
        ScoringInput(1, "python", 1, "A"),
        ScoringInput(2, "python", 1, "B"),
    ]
    answers = {1: "A", 2: "B"}
    r = compute_scores(qs, answers)
    assert r.total_score == 100
    assert r.skill_scores == {"python": 100}


def test_scoring_all_wrong_or_skipped():
    qs = [
        ScoringInput(1, "sql", 1, "A"),
        ScoringInput(2, "sql", 1, "B"),
    ]
    answers = {1: "B", 2: None}  # wrong + skipped
    r = compute_scores(qs, answers)
    assert r.total_score == 0
    assert r.skill_scores == {"sql": 0}


def test_scoring_mixed_across_two_tags():
    qs = [
        ScoringInput(1, "python", 1, "A"),  # correct
        ScoringInput(2, "python", 1, "A"),  # wrong
        ScoringInput(3, "sql", 1, "B"),     # correct
        ScoringInput(4, "sql", 1, "C"),     # skipped
    ]
    answers = {1: "A", 2: "B", 3: "B", 4: None}
    r = compute_scores(qs, answers)
    assert r.skill_scores["python"] == 50  # 1/2
    assert r.skill_scores["sql"] == 50     # 1/2
    assert r.total_score == 50             # 2/4


def test_scoring_points_weighting():
    qs = [
        ScoringInput(1, "python", 3, "A"),  # 3-point question, correct
        ScoringInput(2, "python", 1, "B"),  # 1-point question, wrong
    ]
    answers = {1: "A", 2: "C"}
    r = compute_scores(qs, answers)
    # earned=3, possible=4 -> 3/4 * 100 = 75
    assert r.total_score == 75
    assert r.skill_scores["python"] == 75


def test_scoring_half_up_rounding():
    # 1 of 8 correct -> 12.5 rounds UP to 13
    qs = [ScoringInput(i, "python", 1, "A") for i in range(1, 9)]
    answers = {1: "A"}  # only first correct; rest wrong
    answers.update({i: "B" for i in range(2, 9)})
    r = compute_scores(qs, answers)
    assert r.total_score == 13  # half-up, not 12


def test_scoring_all_tags_included_even_zero():
    qs = [
        ScoringInput(1, "python", 1, "A"),
        ScoringInput(2, "sql", 1, "B"),
    ]
    answers = {1: "A", 2: "A"}  # sql wrong
    r = compute_scores(qs, answers)
    assert "python" in r.skill_scores
    assert "sql" in r.skill_scores
    assert r.skill_scores["sql"] == 0


# ---------------------------------------------------------------------------
# Test 12: Full submit stores correct rows
# ---------------------------------------------------------------------------

def test_submit_stores_correct_rows(client, db_session):
    _, admin_user = _register_admin(client, name="Org12", email="admin-12@p2.com")
    org_id = admin_user["organization_id"]
    lt, learner = _make_learner(db_session, org_id, email="l-12@p2.com")

    course_id = _make_published_course(db_session, org_id)
    ass_id = _make_assessment(db_session, course_id)
    q1 = _add_question(db_session, ass_id, correct_option="A", skill_tag="python")
    q2 = _add_question(db_session, ass_id, correct_option="B", skill_tag="sql")
    q3 = _add_question(db_session, ass_id, correct_option="C", skill_tag="python")
    e_id = _enroll(db_session, org_id, learner.id, course_id)

    # q1=correct(A), q2=wrong(A), q3=skipped(null)
    resp = client.post(
        _submit_url(e_id),
        json={
            "answers": [
                {"question_id": q1, "selected_option": "A"},
                {"question_id": q2, "selected_option": "A"},
                {"question_id": q3, "selected_option": None},
            ]
        },
        headers=_auth(lt),
    )
    assert resp.status_code == 201
    body = resp.json()

    # Result structure
    assert "attempt_id" in body
    assert "assessment_id" in body
    assert "total_score" in body
    assert "skill_scores" in body
    assert "submitted_at" in body

    # Scores: 1 correct / 3 total -> 33% half-up = 33
    assert body["total_score"] == 33
    assert "python" in body["skill_scores"]
    assert "sql" in body["skill_scores"]
    # python: 1 correct of 2 -> 50
    assert body["skill_scores"]["python"] == 50
    # sql: 0 correct of 1 -> 0
    assert body["skill_scores"]["sql"] == 0

    # Check DB: attempt_number=1, passed IS NULL
    attempt = db_session.execute(
        select(AssessmentAttempt).where(AssessmentAttempt.id == body["attempt_id"])
    ).scalar_one()
    assert attempt.attempt_number == 1
    assert attempt.passed is None

    # Check attempt_answers rows
    answers_rows = db_session.execute(
        text("SELECT question_id, selected_option, is_correct FROM attempt_answers WHERE attempt_id = :aid ORDER BY question_id"),
        {"aid": attempt.id},
    ).all()
    assert len(answers_rows) == 3
    answer_map = {row[0]: (row[1], row[2]) for row in answers_rows}
    assert answer_map[q1] == ("A", True)   # correct
    assert answer_map[q2] == ("A", False)  # wrong
    assert answer_map[q3] == (None, False) # skipped


# ---------------------------------------------------------------------------
# Test 13: 422 cases for submit
# ---------------------------------------------------------------------------

def test_submit_422_validation(client, db_session):
    _, admin_user = _register_admin(client, name="Org13", email="admin-13@p2.com")
    org_id = admin_user["organization_id"]
    lt, learner = _make_learner(db_session, org_id, email="l-13@p2.com")

    course_id = _make_published_course(db_session, org_id)
    ass_id = _make_assessment(db_session, course_id)
    q1 = _add_question(db_session, ass_id, correct_option="A", skill_tag="python")
    q2 = _add_question(db_session, ass_id, correct_option="B", skill_tag="sql")
    e_id = _enroll(db_session, org_id, learner.id, course_id)

    # Create a question from a different assessment (another course)
    other_course_id = _make_published_course(db_session, org_id, title="Other")
    other_ass_id = _make_assessment(db_session, other_course_id, title="Other Ass")
    other_q = _add_question(db_session, other_ass_id)

    def submit(answers):
        return client.post(_submit_url(e_id), json={"answers": answers}, headers=_auth(lt))

    # Missing question (only q1, missing q2)
    resp = submit([{"question_id": q1, "selected_option": "A"}])
    assert resp.status_code == 422

    # Unknown question id
    resp = submit([
        {"question_id": q1, "selected_option": "A"},
        {"question_id": 999999, "selected_option": "A"},
    ])
    assert resp.status_code == 422

    # Duplicate question id
    resp = submit([
        {"question_id": q1, "selected_option": "A"},
        {"question_id": q1, "selected_option": "B"},
        {"question_id": q2, "selected_option": "B"},
    ])
    assert resp.status_code == 422

    # Question from another assessment
    resp = submit([
        {"question_id": q1, "selected_option": "A"},
        {"question_id": other_q, "selected_option": "A"},
    ])
    assert resp.status_code == 422

    # Option key not in question's keys (questions have A/B/C/D)
    resp = submit([
        {"question_id": q1, "selected_option": "Z"},
        {"question_id": q2, "selected_option": "B"},
    ])
    assert resp.status_code == 422

    # Wrong body shape (no answers key)
    resp = client.post(_submit_url(e_id), json={"data": []}, headers=_auth(lt))
    assert resp.status_code == 422

    # Verify nothing was saved across all 422 cases
    count = db_session.execute(
        select(func.count()).select_from(AssessmentAttempt)
        .where(AssessmentAttempt.enrollment_id == e_id)
    ).scalar_one()
    assert count == 0


# ---------------------------------------------------------------------------
# Test 14: Second submit -> 409; race -> 409 not 500
# ---------------------------------------------------------------------------

def test_second_submit_returns_409(client, db_session):
    lt, _, _, ass_id, q_id, e_id = _setup_full(
        db_session, client,
        org_name="Org14", admin_email="admin-14@p2.com", learner_email="l-14@p2.com",
    )
    answers = [{"question_id": q_id, "selected_option": "A"}]

    resp1 = client.post(_submit_url(e_id), json={"answers": answers}, headers=_auth(lt))
    assert resp1.status_code == 201

    resp2 = client.post(_submit_url(e_id), json={"answers": answers}, headers=_auth(lt))
    assert resp2.status_code == 409
    assert "already submitted" in resp2.json()["detail"].lower()

    # Exactly one attempt exists
    count = db_session.execute(
        select(func.count()).select_from(AssessmentAttempt)
        .where(AssessmentAttempt.enrollment_id == e_id)
    ).scalar_one()
    assert count == 1


def test_submit_race_condition_returns_409(client, db_session):
    lt, _, _, ass_id, q_id, e_id = _setup_full(
        db_session, client,
        org_name="Org14r", admin_email="admin-14r@p2.com", learner_email="l-14r@p2.com",
    )
    answers = [{"question_id": q_id, "selected_option": "A"}]

    # Simulate race: insert attempt directly in DB so the pre-check in service finds it
    db_session.execute(
        text(
            "INSERT INTO assessment_attempts (enrollment_id, assessment_id, attempt_number,"
            " skill_scores, total_score) VALUES (:eid, :aid, 1, '{}', 0)"
        ),
        {"eid": e_id, "aid": ass_id},
    )

    resp = client.post(_submit_url(e_id), json={"answers": answers}, headers=_auth(lt))
    assert resp.status_code == 409
    assert resp.status_code != 500


# ---------------------------------------------------------------------------
# Test 15: Enrollment status unchanged, last_activity_at updated
# ---------------------------------------------------------------------------

def test_enrollment_status_unchanged_last_activity_updated(client, db_session):
    lt, _, _, ass_id, q_id, e_id = _setup_full(
        db_session, client,
        org_name="Org15", admin_email="admin-15@p2.com", learner_email="l-15@p2.com",
    )
    answers = [{"question_id": q_id, "selected_option": "A"}]

    # Capture last_activity_at before submit
    before = db_session.execute(
        text("SELECT status, last_activity_at FROM enrollments WHERE id = :id"),
        {"id": e_id},
    ).one()
    assert before[0] == "assessment_pending"

    resp = client.post(_submit_url(e_id), json={"answers": answers}, headers=_auth(lt))
    assert resp.status_code == 201

    after = db_session.execute(
        text("SELECT status, last_activity_at FROM enrollments WHERE id = :id"),
        {"id": e_id},
    ).one()
    assert after[0] == "assessment_pending"  # status NOT changed
    assert after[1] >= before[1]             # last_activity_at moved forward or same


# ---------------------------------------------------------------------------
# Test 16: Atomic transaction — partial failure leaves no attempt
# ---------------------------------------------------------------------------

def test_submit_atomic_no_attempt_on_failure(client, db_session):
    lt, _, _, ass_id, q_id, e_id = _setup_full(
        db_session, client,
        org_name="Org16", admin_email="admin-16@p2.com", learner_email="l-16@p2.com",
    )
    answers = [{"question_id": q_id, "selected_option": "A"}]

    # TestClient raises unhandled server exceptions to the test by default.
    # Catch the RuntimeError the service re-raises after rollback.
    with patch(
        "backend.repositories.attempt_repository.AttemptRepository.bulk_create_answers",
        side_effect=RuntimeError("injected failure"),
    ):
        with pytest.raises(RuntimeError, match="injected failure"):
            client.post(_submit_url(e_id), json={"answers": answers}, headers=_auth(lt))

    # Service called self.db.rollback() before re-raising; the flushed attempt
    # row must have been undone (create_savepoint mode preserves the outer
    # test transaction so db_session is still usable here).
    count = db_session.execute(
        select(func.count()).select_from(AssessmentAttempt)
        .where(AssessmentAttempt.enrollment_id == e_id)
    ).scalar_one()
    assert count == 0


# ---------------------------------------------------------------------------
# Test 17: Result endpoint
# ---------------------------------------------------------------------------

def test_onboarding_result_404_before_submit_correct_after(client, db_session):
    lt, _, _, ass_id, q_id, e_id = _setup_full(
        db_session, client,
        org_name="Org17", admin_email="admin-17@p2.com", learner_email="l-17@p2.com",
    )
    answers = [{"question_id": q_id, "selected_option": "A"}]

    # 404 before submit
    resp = client.get(_result_url(e_id), headers=_auth(lt))
    assert resp.status_code == 404

    # Submit
    submit_resp = client.post(_submit_url(e_id), json={"answers": answers}, headers=_auth(lt))
    assert submit_resp.status_code == 201
    submit_body = submit_resp.json()

    # Result now available
    resp = client.get(_result_url(e_id), headers=_auth(lt))
    assert resp.status_code == 200
    body = resp.json()

    assert body["attempt_id"] == submit_body["attempt_id"]
    assert body["assessment_id"] == submit_body["assessment_id"]
    assert body["total_score"] == submit_body["total_score"]
    assert body["skill_scores"] == submit_body["skill_scores"]
    assert "submitted_at" in body

    # No per-question data
    raw = resp.text
    assert "correct_option" not in raw
    assert "question_text" not in raw


# ---------------------------------------------------------------------------
# Test 18: Enrollment list/detail with onboarding_result after submit
# ---------------------------------------------------------------------------

def test_enrollment_detail_includes_result_after_submit(client, db_session):
    lt, _, _, ass_id, q_id, e_id = _setup_full(
        db_session, client,
        org_name="Org18", admin_email="admin-18@p2.com", learner_email="l-18@p2.com",
    )
    answers = [{"question_id": q_id, "selected_option": "A"}]

    # Before submit: onboarding_submitted=False, onboarding_result=None
    resp = client.get(f"/learner/enrollments/{e_id}", headers=_auth(lt))
    assert resp.status_code == 200
    body = resp.json()
    assert body["onboarding_submitted"] is False
    assert body["onboarding_result"] is None

    # List: onboarding_submitted=False
    resp = client.get("/learner/enrollments", headers=_auth(lt))
    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["onboarding_submitted"] is False

    # Submit
    resp = client.post(_submit_url(e_id), json={"answers": answers}, headers=_auth(lt))
    assert resp.status_code == 201

    # Detail: onboarding_submitted=True, onboarding_result populated
    resp = client.get(f"/learner/enrollments/{e_id}", headers=_auth(lt))
    assert resp.status_code == 200
    body = resp.json()
    assert body["onboarding_submitted"] is True
    assert body["onboarding_result"] is not None
    result = body["onboarding_result"]
    assert "attempt_id" in result
    assert "total_score" in result
    assert "skill_scores" in result
    assert "submitted_at" in result

    # List: onboarding_submitted=True
    resp = client.get("/learner/enrollments", headers=_auth(lt))
    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["onboarding_submitted"] is True


# ---------------------------------------------------------------------------
# Test 19: Regression — no sensitive fields in any learner response
# ---------------------------------------------------------------------------

def test_no_sensitive_fields_in_learner_responses(client, db_session):
    _, admin_user = _register_admin(client, name="Org19", email="admin-19@p2.com")
    org_id = admin_user["organization_id"]
    lt, learner = _make_learner(db_session, org_id, email="l-19@p2.com")

    course_id = _make_published_course(db_session, org_id)
    ass_id = _make_assessment(db_session, course_id)
    q1 = _add_question(db_session, ass_id, correct_option="A", skill_tag="python")
    q2 = _add_question(db_session, ass_id, correct_option="B", skill_tag="sql")
    e_id = _enroll(db_session, org_id, learner.id, course_id)

    responses_to_check = []

    # GET onboarding-assessment
    r = client.get(_assessment_url(e_id), headers=_auth(lt))
    assert r.status_code == 200
    responses_to_check.append(("GET onboarding-assessment", r.text))

    # POST submit
    r = client.post(
        _submit_url(e_id),
        json={"answers": [
            {"question_id": q1, "selected_option": "A"},
            {"question_id": q2, "selected_option": None},
        ]},
        headers=_auth(lt),
    )
    assert r.status_code == 201
    responses_to_check.append(("POST submit", r.text))

    # GET result
    r = client.get(_result_url(e_id), headers=_auth(lt))
    assert r.status_code == 200
    responses_to_check.append(("GET result", r.text))

    # GET enrollment detail
    r = client.get(f"/learner/enrollments/{e_id}", headers=_auth(lt))
    assert r.status_code == 200
    responses_to_check.append(("GET enrollment detail", r.text))

    # GET enrollment list
    r = client.get("/learner/enrollments", headers=_auth(lt))
    assert r.status_code == 200
    responses_to_check.append(("GET enrollment list", r.text))

    for label, raw in responses_to_check:
        assert "correct_option" not in raw, f"{label} leaks correct_option"
        assert '"points"' not in raw, f"{label} leaks points"

    # skill_tag must not appear in question-related responses
    for label, raw in responses_to_check[:2]:  # assessment GET and submit response
        assert '"skill_tag"' not in raw, f"{label} leaks skill_tag in question context"
