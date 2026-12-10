"""Progress tracking tests — Phase 3 (module quiz, quiz gate, leaks)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.models.assessment import Assessment
from backend.models.assessment_attempt import AssessmentAttempt
from backend.models.attempt_answer import AttemptAnswer
from backend.models.question import Question
from backend.repositories.attempt_repository import AttemptRepository
from tests.test_progress_phase1 import _auth, _seed_course_with_path, _seed_org_and_users


def _add_quiz(
    db_session,
    *,
    course_id: int,
    module_id: int,
    skill_tag: str = "skill-1",
    status: str = "published",
    pass_percent: int | None = 70,
    questions_spec: list[tuple[str, int]] | None = None,
):
    quiz = Assessment(
        course_id=course_id,
        module_id=module_id,
        ass_type="module_quiz",
        title="Module Quiz",
        status=status,
        pass_percent=pass_percent,
    )
    db_session.add(quiz)
    db_session.flush()

    specs = questions_spec or [("A", 1), ("B", 1)]
    questions: list[Question] = []
    for idx, (correct, pts) in enumerate(specs, start=1):
        q = Question(
            assessment_id=quiz.id,
            question_text=f"Quiz question {idx}?",
            options=[
                {"key": "A", "text": f"Opt A{idx}"},
                {"key": "B", "text": f"Opt B{idx}"},
                {"key": "C", "text": f"Opt C{idx}"},
                {"key": "D", "text": f"Opt D{idx}"},
            ],
            correct_option=correct,
            skill_tag=skill_tag,
            points=pts,
        )
        questions.append(q)
    db_session.add_all(questions)
    db_session.commit()
    return quiz, questions


# 4. Forbidden fields on quiz submit return 422
def test_quiz_submit_forbidden_fields_return_422(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    course, modules, enrollment, _ = _seed_course_with_path(
        db_session, org_id=org.id, admin_id=admin.id, learner_id=learner.id
    )
    _, questions = _add_quiz(db_session, course_id=course.id, module_id=modules[0].id)

    valid_answers = [
        {"question_id": q.id, "selected_option": "A"} for q in questions
    ]
    for forbidden in (
        "total_score",
        "passed",
        "is_correct",
        "attempt_number",
        "module_id",
        "enrollment_id",
        "user_id",
        "organization_id",
    ):
        resp = client.post(
            f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
            json={"answers": valid_answers, forbidden: 1},
            headers=_auth(learner_token),
        )
        assert resp.status_code == 422, f"Expected 422 for {forbidden}"


# 9 & 20. Quiz gate on complete + quiz_passed and has_quiz in progress items
def test_quiz_gate_and_progress_quiz_flags(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    course, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=4,
    )
    # Module 0: published quiz with pass_percent=70 (gated)
    _, q_gated = _add_quiz(
        db_session,
        course_id=course.id,
        module_id=modules[0].id,
        skill_tag=modules[0].skill_tag,
        status="published",
        pass_percent=70,
    )
    # Module 1: published quiz with pass_percent=None (no gate)
    _add_quiz(
        db_session,
        course_id=course.id,
        module_id=modules[1].id,
        skill_tag=modules[1].skill_tag,
        status="published",
        pass_percent=None,
    )
    # Module 2: draft quiz (no gate, has_quiz=False)
    _add_quiz(
        db_session,
        course_id=course.id,
        module_id=modules[2].id,
        skill_tag=modules[2].skill_tag,
        status="draft",
        pass_percent=70,
    )
    # Module 3: no quiz (no gate, has_quiz=False)

    # Initial progress flags
    p0 = client.get(
        f"/learner/enrollments/{enrollment.id}/progress", headers=_auth(learner_token)
    ).json()
    assert p0["items"][0]["has_quiz"] is True and p0["items"][0]["quiz_passed"] is False
    assert p0["items"][1]["has_quiz"] is True and p0["items"][1]["quiz_passed"] is None
    assert p0["items"][2]["has_quiz"] is False and p0["items"][2]["quiz_passed"] is None
    assert p0["items"][3]["has_quiz"] is False and p0["items"][3]["quiz_passed"] is None

    # Ungated modules (no pass_percent, draft quiz, no quiz) can complete immediately
    for idx in (1, 2, 3):
        assert (
            client.post(
                f"/learner/enrollments/{enrollment.id}/modules/{modules[idx].id}/complete",
                headers=_auth(learner_token),
            ).status_code
            == 200
        )

    # Gated module 0 -> 409 before passing attempt
    r_block = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/complete",
        headers=_auth(learner_token),
    )
    assert r_block.status_code == 409
    assert r_block.json()["detail"] == "Pass the module quiz first"

    # Failing attempt (0/2 = 0%) -> still 409 and quiz_passed=False
    r_fail = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
        json={
            "answers": [
                {"question_id": q_gated[0].id, "selected_option": "D"},
                {"question_id": q_gated[1].id, "selected_option": "D"},
            ]
        },
        headers=_auth(learner_token),
    )
    assert r_fail.status_code == 201
    assert r_fail.json()["passed"] is False
    assert (
        client.post(
            f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/complete",
            headers=_auth(learner_token),
        ).status_code
        == 409
    )

    # Passing attempt (2/2 = 100%) -> quiz_passed=True and complete succeeds
    r_pass = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
        json={
            "answers": [
                {"question_id": q_gated[0].id, "selected_option": "A"},
                {"question_id": q_gated[1].id, "selected_option": "B"},
            ]
        },
        headers=_auth(learner_token),
    )
    assert r_pass.status_code == 201
    assert r_pass.json()["passed"] is True

    r_ok = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/complete",
        headers=_auth(learner_token),
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "completed"
    assert r_ok.json()["items"][0]["quiz_passed"] is True


# 15 & 21. GET quiz: auth, tenancy, draft/no quiz 404, skipped 409, no admin fields leaked
def test_get_module_quiz_and_no_leaks(client, db_session):
    org, admin, admin_token, learner, learner_token = _seed_org_and_users(db_session)
    course, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=3,
        skip_last=True,
    )
    # Module 0: published quiz; Module 1: draft quiz; Module 2: skipped
    _add_quiz(
        db_session,
        course_id=course.id,
        module_id=modules[0].id,
        status="published",
        pass_percent=80,
    )
    _add_quiz(
        db_session,
        course_id=course.id,
        module_id=modules[1].id,
        status="draft",
    )

    url_pub = f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz"
    assert client.get(url_pub).status_code == 401
    assert client.get(url_pub, headers=_auth(admin_token)).status_code == 403

    # Draft quiz -> 404
    assert (
        client.get(
            f"/learner/enrollments/{enrollment.id}/modules/{modules[1].id}/quiz",
            headers=_auth(learner_token),
        ).status_code
        == 404
    )
    # Skipped module -> 409
    assert (
        client.get(
            f"/learner/enrollments/{enrollment.id}/modules/{modules[2].id}/quiz",
            headers=_auth(learner_token),
        ).status_code
        == 409
    )

    resp = client.get(url_pub, headers=_auth(learner_token))
    assert resp.status_code == 200
    data = resp.json()
    assert data["pass_percent"] == 80
    assert data["attempts_count"] == 0
    assert len(data["questions"]) == 2
    assert [q["id"] for q in data["questions"]] == sorted(
        q["id"] for q in data["questions"]
    )

    for forbidden in (
        "correct_option",
        "skill_tag",
        "points",
        "organization_id",
        "user_id",
        "transcript",
        "content_text",
        "video_url",
    ):
        assert forbidden not in resp.text


# 16. Submit scoring, retakes (1, 2, 3), passed=None when pass_percent=None, dropped reactivation, completed 409
def test_quiz_submit_scoring_retakes_and_dropped_reactivation(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    course, modules, enrollment, _ = _seed_course_with_path(
        db_session,
        org_id=org.id,
        admin_id=admin.id,
        learner_id=learner.id,
        module_count=2,
    )
    # Module 0: pass_percent=60, weighted points (1 and 3 -> 1/4 = 25%, 3/4 = 75%)
    _, q_mod0 = _add_quiz(
        db_session,
        course_id=course.id,
        module_id=modules[0].id,
        pass_percent=60,
        questions_spec=[("A", 1), ("B", 3)],
    )
    # Module 1: pass_percent=None
    _, q_mod1 = _add_quiz(
        db_session,
        course_id=course.id,
        module_id=modules[1].id,
        pass_percent=None,
        questions_spec=[("A", 1)],
    )

    # Set enrollment to dropped to test reactivation on quiz submit
    enrollment.status = "dropped"
    enrollment.dropped_at = datetime.now(timezone.utc) - timedelta(days=1)
    enrollment.dropped_module_id = modules[0].id
    db_session.commit()

    # Attempt 1: 1 of 4 pts = 25% -> failed
    r1 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
        json={
            "answers": [
                {"question_id": q_mod0[0].id, "selected_option": "A"},
                {"question_id": q_mod0[1].id, "selected_option": None},
            ]
        },
        headers=_auth(learner_token),
    )
    assert r1.status_code == 201
    d1 = r1.json()
    assert d1["attempt_number"] == 1
    assert d1["total_score"] == 25
    assert d1["passed"] is False
    assert d1["pass_percent"] == 60
    assert set(d1.keys()) == {
        "attempt_id",
        "attempt_number",
        "total_score",
        "passed",
        "pass_percent",
    }

    db_session.refresh(enrollment)
    assert enrollment.status == "active"
    assert enrollment.dropped_at is None
    assert enrollment.dropped_module_id is None

    # Attempt 2: 3 of 4 pts = 75% -> passed
    r2 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
        json={
            "answers": [
                {"question_id": q_mod0[0].id, "selected_option": "D"},
                {"question_id": q_mod0[1].id, "selected_option": "B"},
            ]
        },
        headers=_auth(learner_token),
    )
    assert r2.status_code == 201
    assert r2.json()["attempt_number"] == 2
    assert r2.json()["total_score"] == 75
    assert r2.json()["passed"] is True

    # Attempt 3: unlimited retakes
    r3 = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
        json={
            "answers": [
                {"question_id": q_mod0[0].id, "selected_option": "A"},
                {"question_id": q_mod0[1].id, "selected_option": "B"},
            ]
        },
        headers=_auth(learner_token),
    )
    assert r3.status_code == 201
    assert r3.json()["attempt_number"] == 3
    assert r3.json()["total_score"] == 100

    # Verify attempts_count on GET quiz and attempt_answers rows
    quiz_get = client.get(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz",
        headers=_auth(learner_token),
    ).json()
    assert quiz_get["attempts_count"] == 3

    answers = (
        db_session.execute(
            select(AttemptAnswer).where(
                AttemptAnswer.attempt_id == d1["attempt_id"]
            )
        )
        .scalars()
        .all()
    )
    assert len(answers) == 2

    # Module 1 (pass_percent=None) -> passed is None
    r_null = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[1].id}/quiz/submit",
        json={"answers": [{"question_id": q_mod1[0].id, "selected_option": "A"}]},
        headers=_auth(learner_token),
    )
    assert r_null.status_code == 201
    assert r_null.json()["passed"] is None
    assert r_null.json()["pass_percent"] is None

    # Complete both modules -> quiz submit afterwards returns 409 "Course already completed"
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
    r_after = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
        json={
            "answers": [
                {"question_id": q_mod0[0].id, "selected_option": "A"},
                {"question_id": q_mod0[1].id, "selected_option": "B"},
            ]
        },
        headers=_auth(learner_token),
    )
    assert r_after.status_code == 409
    assert r_after.json()["detail"] == "Course already completed"


# 17. 422 validation cases save nothing
def test_quiz_submit_422_cases_save_nothing(client, db_session):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    course, modules, enrollment, _ = _seed_course_with_path(
        db_session, org_id=org.id, admin_id=admin.id, learner_id=learner.id
    )
    quiz, questions = _add_quiz(
        db_session, course_id=course.id, module_id=modules[0].id
    )
    _, other_questions = _add_quiz(
        db_session, course_id=course.id, module_id=modules[1].id
    )

    bad_payloads = [
        # Missing question
        {"answers": [{"question_id": questions[0].id, "selected_option": "A"}]},
        # Unknown id
        {
            "answers": [
                {"question_id": questions[0].id, "selected_option": "A"},
                {"question_id": 999999, "selected_option": "B"},
            ]
        },
        # Duplicate id
        {
            "answers": [
                {"question_id": questions[0].id, "selected_option": "A"},
                {"question_id": questions[0].id, "selected_option": "A"},
            ]
        },
        # Question from another quiz
        {
            "answers": [
                {"question_id": questions[0].id, "selected_option": "A"},
                {"question_id": other_questions[0].id, "selected_option": "A"},
            ]
        },
        # Invalid option key
        {
            "answers": [
                {"question_id": questions[0].id, "selected_option": "Z"},
                {"question_id": questions[1].id, "selected_option": "B"},
            ]
        },
    ]

    url = f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit"
    for payload in bad_payloads:
        assert client.post(url, json=payload, headers=_auth(learner_token)).status_code == 422

    attempts = (
        db_session.execute(
            select(AssessmentAttempt).where(
                AssessmentAttempt.enrollment_id == enrollment.id,
                AssessmentAttempt.assessment_id == quiz.id,
            )
        )
        .scalars()
        .all()
    )
    assert attempts == []


# 18. Atomicity: injected failure while inserting answers leaves no attempt row
def test_quiz_submit_atomicity_on_answer_insert_failure(
    client, db_session, monkeypatch
):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    course, modules, enrollment, _ = _seed_course_with_path(
        db_session, org_id=org.id, admin_id=admin.id, learner_id=learner.id
    )
    quiz, questions = _add_quiz(
        db_session, course_id=course.id, module_id=modules[0].id
    )

    def _boom(*_args, **_kwargs):
        raise RuntimeError("Simulated DB failure")

    monkeypatch.setattr(AttemptRepository, "bulk_create_answers", _boom)

    with client:
        try:
            resp = client.post(
                f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
                json={
                    "answers": [
                        {"question_id": q.id, "selected_option": "A"}
                        for q in questions
                    ]
                },
                headers=_auth(learner_token),
            )
            assert resp.status_code == 500
        except RuntimeError:
            pass

    attempts = (
        db_session.execute(
            select(AssessmentAttempt).where(
                AssessmentAttempt.enrollment_id == enrollment.id,
                AssessmentAttempt.assessment_id == quiz.id,
            )
        )
        .scalars()
        .all()
    )
    assert attempts == []


# 19. Simulated unique-constraint race on attempt_number returns 409, not 500
def test_quiz_submit_attempt_number_race_returns_409(
    client, db_session, monkeypatch
):
    org, admin, _, learner, learner_token = _seed_org_and_users(db_session)
    course, modules, enrollment, _ = _seed_course_with_path(
        db_session, org_id=org.id, admin_id=admin.id, learner_id=learner.id
    )
    _, questions = _add_quiz(
        db_session, course_id=course.id, module_id=modules[0].id
    )

    def _race_error(*_args, **_kwargs):
        raise IntegrityError(
            "INSERT INTO assessment_attempts ...",
            {},
            Exception(
                'duplicate key value violates unique constraint '
                '"uq_assessment_attempts_enrollment_assessment_attempt"'
            ),
        )

    monkeypatch.setattr(AttemptRepository, "create_attempt", _race_error)

    resp = client.post(
        f"/learner/enrollments/{enrollment.id}/modules/{modules[0].id}/quiz/submit",
        json={
            "answers": [
                {"question_id": q.id, "selected_option": "A"} for q in questions
            ]
        },
        headers=_auth(learner_token),
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "Please try again"
