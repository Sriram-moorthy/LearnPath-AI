"""Assessment, generation, question, and course-publish tests (Phase 3)."""

from __future__ import annotations

import logging

from sqlalchemy import select

from backend.auth.security import create_access_token, hash_password
from backend.core.config import reset_settings
from backend.llm.client import LLMProviderError
from backend.models.assessment import Assessment
from backend.models.assessment_attempt import AssessmentAttempt
from backend.models.enrollment import Enrollment
from backend.models.question import Question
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


def _make_user(db_session, *, organization_id: int, role="learner", email="learner@example.com"):
    user = User(
        organization_id=organization_id,
        user_name="Test User",
        email=email,
        password_hash=hash_password("password12345"),
        role=role,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_course_and_module(client, token: str, *, skill_tag="python", title="Module 1"):
    c = client.post("/courses", json={"title": "Course 1"}, headers=_auth(token))
    assert c.status_code == 201
    course_id = c.json()["id"]
    m = client.post(
        f"/courses/{course_id}/modules",
        json={
            "title": title,
            "description": "Learn Python basics and core syntax.",
            "video_url": "https://example.com/v.mp4",
            "difficulty": "beginner",
            "skill_tag": skill_tag,
            "transcript": "Python variables and loops.",
        },
        headers=_auth(token),
    )
    assert m.status_code == 201
    return course_id, m.json()["id"]


def _llm_question(idx: int, *, skill_tag: str | None = None):
    q = {
        "question_text": f"Question {idx}: what is Python?",
        "options": [
            {"key": "A", "text": f"Opt {idx}A"},
            {"key": "B", "text": f"Opt {idx}B"},
            {"key": "C", "text": f"Opt {idx}C"},
            {"key": "D", "text": f"Opt {idx}D"},
        ],
        "correct_option": "A",
    }
    if skill_tag is not None:
        q["skill_tag"] = skill_tag
    return q


def _manual_question_payload(**overrides):
    base = {
        "question_text": "What does len([1, 2, 3]) return?",
        "options": [
            {"key": "A", "text": "2"},
            {"key": "B", "text": "3"},
            {"key": "C", "text": "4"},
        ],
        "correct_option": "B",
    }
    base.update(overrides)
    return base


# Tests 1, 2, 3 (assessment & question auth, tenancy 404, extra fields 422)
def test_assessment_and_question_auth_tenancy_and_extra_fields(client, db_session):
    token_a, user_a = _register_admin(client, name="Org A", email="a@example.com")
    token_b, _ = _register_admin(client, name="Org B", email="b@example.com")
    learner = _make_user(db_session, organization_id=user_a["organization_id"])
    learner_token = create_access_token(
        user_id=learner.id, organization_id=learner.organization_id, role="learner"
    )

    course_id, module_id = _create_course_and_module(client, token_a)
    quiz = client.post(
        f"/courses/{course_id}/modules/{module_id}/quiz", headers=_auth(token_a)
    ).json()
    onboarding = client.post(
        f"/courses/{course_id}/onboarding-assessment", headers=_auth(token_a)
    ).json()
    q = client.post(
        f"/assessments/{quiz['id']}/questions",
        json=_manual_question_payload(),
        headers=_auth(token_a),
    ).json()

    # Auth 401/403 sample on assessments router
    for method, path in [
        ("GET", f"/assessments/{quiz['id']}"),
        ("POST", f"/courses/{course_id}/modules/{module_id}/quiz/generate"),
        ("POST", f"/assessments/{quiz['id']}/questions"),
    ]:
        assert client.request(method, path).status_code == 401
        assert client.request(method, path, headers=_auth(learner_token)).status_code == 403

    # Cross-org tenancy -> 404
    cross_org_checks = [
        ("POST", f"/courses/{course_id}/modules/{module_id}/quiz", None),
        ("POST", f"/courses/{course_id}/modules/{module_id}/quiz/generate", None),
        ("GET", f"/courses/{course_id}/modules/{module_id}/quiz", None),
        ("POST", f"/courses/{course_id}/onboarding-assessment", None),
        ("POST", f"/courses/{course_id}/onboarding-assessment/generate", None),
        ("GET", f"/courses/{course_id}/onboarding-assessment", None),
        ("GET", f"/assessments/{quiz['id']}", None),
        ("PATCH", f"/assessments/{quiz['id']}", {"title": "Hijacked"}),
        ("POST", f"/assessments/{quiz['id']}/publish", None),
        ("POST", f"/assessments/{quiz['id']}/unpublish", None),
        ("POST", f"/assessments/{quiz['id']}/questions", _manual_question_payload()),
        ("PATCH", f"/questions/{q['id']}", {"question_text": "Hijacked question?"}),
        ("DELETE", f"/questions/{q['id']}", None),
        ("GET", f"/assessments/{onboarding['id']}", None),
    ]
    for method, path, body in cross_org_checks:
        r = client.request(method, path, json=body, headers=_auth(token_b))
        assert r.status_code == 404, f"Expected 404 for {method} {path}, got {r.status_code}"

    # Extra/forbidden fields -> 422
    assert (
        client.patch(
            f"/assessments/{quiz['id']}",
            json={"title": "X", "status": "published"},
            headers=_auth(token_a),
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/assessments/{quiz['id']}/questions",
            json={**_manual_question_payload(), "organization_id": 1},
            headers=_auth(token_a),
        ).status_code
        == 422
    )


# Test 7 (complete publish path + grouped summaries in GET /courses/{id})
def test_course_publish_full_flow_and_summaries(client, fake_llm_client):
    token, _ = _register_admin(client)
    course_id, m1_id = _create_course_and_module(client, token, skill_tag="python", title="M1")
    m2 = client.post(
        f"/courses/{course_id}/modules",
        json={
            "title": "M2",
            "description": "Learn SQL joins and aggregations.",
            "video_url": "https://example.com/v2.mp4",
            "difficulty": "intermediate",
            "skill_tag": "sql",
        },
        headers=_auth(token),
    ).json()

    # Create draft onboarding with 0 questions
    onb = client.post(
        f"/courses/{course_id}/onboarding-assessment", headers=_auth(token)
    ).json()
    r1 = client.post(f"/courses/{course_id}/publish", headers=_auth(token))
    assert r1.status_code == 422
    assert len(r1.json()["detail"]["issues"]) == 2

    # Add only python question, publish onboarding
    client.post(
        f"/assessments/{onb['id']}/questions",
        json=_manual_question_payload(skill_tag="python"),
        headers=_auth(token),
    )
    assert (
        client.post(f"/assessments/{onb['id']}/publish", headers=_auth(token)).status_code
        == 200
    )

    # Missing sql question -> 422
    r2 = client.post(f"/courses/{course_id}/publish", headers=_auth(token))
    assert r2.status_code == 422
    assert any("sql" in issue for issue in r2.json()["detail"]["issues"])

    # Unpublish onboarding, add sql question, republish onboarding
    assert (
        client.post(f"/assessments/{onb['id']}/unpublish", headers=_auth(token)).status_code
        == 200
    )
    client.post(
        f"/assessments/{onb['id']}/questions",
        json=_manual_question_payload(
            question_text="What does SELECT * FROM users do?", skill_tag="sql"
        ),
        headers=_auth(token),
    )
    assert (
        client.post(f"/assessments/{onb['id']}/publish", headers=_auth(token)).status_code
        == 200
    )

    # Also create a module quiz on m1 with 1 question
    quiz = client.post(
        f"/courses/{course_id}/modules/{m1_id}/quiz", headers=_auth(token)
    ).json()
    client.post(
        f"/assessments/{quiz['id']}/questions",
        json=_manual_question_payload(),
        headers=_auth(token),
    )

    # Course detail now shows summaries and empty publish_issues
    detail = client.get(f"/courses/{course_id}", headers=_auth(token)).json()
    assert detail["publish_issues"] == []
    assert detail["onboarding_assessment"] == {
        "id": onb["id"],
        "status": "published",
        "question_count": 2,
    }
    assert detail["modules"][0]["quiz"] == {
        "id": quiz["id"],
        "status": "draft",
        "question_count": 1,
    }
    assert detail["modules"][1]["quiz"] is None

    # Publish succeeds -> 200; second publish -> 409
    pub = client.post(f"/courses/{course_id}/publish", headers=_auth(token))
    assert pub.status_code == 200
    assert pub.json()["status"] == "published"

    pub2 = client.post(f"/courses/{course_id}/publish", headers=_auth(token))
    assert pub2.status_code == 409


# Tests 14 & 15: Module quiz generation, regeneration, and published 409
def test_module_quiz_generate_and_regenerate(client, fake_llm_client):
    token, _ = _register_admin(client)
    course_id, module_id = _create_course_and_module(client, token, skill_tag="  Python  ")

    fake_llm_client.set_responses(
        [
            {"questions": [_llm_question(i) for i in range(1, 5)]},
            {"questions": [_llm_question(i) for i in range(10, 14)]},
        ]
    )

    r1 = client.post(
        f"/courses/{course_id}/modules/{module_id}/quiz/generate",
        json={"question_count": 4},
        headers=_auth(token),
    )
    assert r1.status_code == 201
    d1 = r1.json()
    assert d1["ass_type"] == "module_quiz"
    assert d1["status"] == "draft"
    assert d1["pass_percent"] is None
    assert d1["llm_model"] == "fake-gemini-model"
    assert d1["generated_at"] is not None
    assert len(d1["questions"]) == 4
    assert all(q["skill_tag"] == "python" for q in d1["questions"])
    assert all(len(q["options"]) == 4 for q in d1["questions"])
    old_ids = {q["id"] for q in d1["questions"]}

    # Regenerate draft -> 200, replaces questions
    r2 = client.post(
        f"/courses/{course_id}/modules/{module_id}/quiz/generate",
        json={"question_count": 4},
        headers=_auth(token),
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["id"] == d1["id"]
    new_ids = {q["id"] for q in d2["questions"]}
    assert old_ids.isdisjoint(new_ids)

    # Publish -> regenerating returns 409
    assert (
        client.post(f"/assessments/{d1['id']}/publish", headers=_auth(token)).status_code
        == 200
    )
    r3 = client.post(
        f"/courses/{course_id}/modules/{module_id}/quiz/generate",
        json={"question_count": 4},
        headers=_auth(token),
    )
    assert r3.status_code == 409


# Test 16: Retry on invalid output, 502 saves nothing, no DB transaction open during LLM
def test_generation_retry_failure_saves_nothing_and_no_db_tx_during_llm(
    client, db_session, fake_llm_client
):
    token, _ = _register_admin(client)
    course_id, module_id = _create_course_and_module(client, token)

    tx_states_during_llm: list[bool] = []

    def _valid_callback(*_args):
        tx_states_during_llm.append(db_session.in_transaction())
        return {"questions": [_llm_question(i) for i in range(1, 6)]}

    # Invalid once, then valid -> succeeds and no DB transaction was open during LLM call
    fake_llm_client.set_responses(["bad-json", _valid_callback])
    r1 = client.post(
        f"/courses/{course_id}/modules/{module_id}/quiz/generate",
        headers=_auth(token),
    )
    assert r1.status_code == 201
    assert tx_states_during_llm == [False]

    # Test on a second module: invalid twice -> 502 and no assessment row exists
    m2 = client.post(
        f"/courses/{course_id}/modules",
        json={
            "title": "M2",
            "description": "Another module description.",
            "video_url": "https://example.com/v2.mp4",
            "difficulty": "beginner",
            "skill_tag": "python",
        },
        headers=_auth(token),
    ).json()

    fake_llm_client.set_responses(["bad-json", "still-bad"])
    r2 = client.post(
        f"/courses/{course_id}/modules/{m2['id']}/quiz/generate",
        headers=_auth(token),
    )
    assert r2.status_code == 502
    assert (
        r2.json()["detail"]
        == "The AI service could not generate a valid assessment. Please try again, or write the questions by hand."
    )
    assert (
        db_session.execute(
            select(Assessment).where(Assessment.module_id == m2["id"])
        ).scalar_one_or_none()
        is None
    )

    # Provider timeout -> 502 and saves nothing
    fake_llm_client.set_responses([LLMProviderError("TimeoutError")])
    r3 = client.post(
        f"/courses/{course_id}/modules/{m2['id']}/quiz/generate",
        headers=_auth(token),
    )
    assert r3.status_code == 502
    assert (
        db_session.execute(
            select(Assessment).where(Assessment.module_id == m2["id"])
        ).scalar_one_or_none()
        is None
    )


# Test 17: LLM not configured -> 503
def test_generation_returns_503_when_not_configured(client, fake_llm_client):
    token, _ = _register_admin(client)
    course_id, module_id = _create_course_and_module(client, token)

    fake_llm_client.not_configured = True
    r1 = client.post(
        f"/courses/{course_id}/modules/{module_id}/quiz/generate",
        headers=_auth(token),
    )
    assert r1.status_code == 503

    r2 = client.post(
        f"/courses/{course_id}/onboarding-assessment/generate",
        headers=_auth(token),
    )
    assert r2.status_code == 503


# Tests 18 & 19: Onboarding generation, archived modules ignored, unknown tag 502, >50 -> 422
def test_onboarding_generation_and_limits(client, db_session, fake_llm_client):
    token, _ = _register_admin(client)
    c_id = client.post("/courses", json={"title": "Empty"}, headers=_auth(token)).json()["id"]

    # No modules -> 409
    assert (
        client.post(
            f"/courses/{c_id}/onboarding-assessment/generate", headers=_auth(token)
        ).status_code
        == 409
    )

    # Add 2 active modules (python, sql) and 1 archived module (rust)
    client.post(
        f"/courses/{c_id}/modules",
        json={
            "title": "Py",
            "description": "Python module description.",
            "video_url": "https://example.com/1.mp4",
            "difficulty": "beginner",
            "skill_tag": "python",
        },
        headers=_auth(token),
    )
    client.post(
        f"/courses/{c_id}/modules",
        json={
            "title": "SQL",
            "description": "SQL module description.",
            "video_url": "https://example.com/2.mp4",
            "difficulty": "intermediate",
            "skill_tag": "sql",
        },
        headers=_auth(token),
    )
    rust_mod = client.post(
        f"/courses/{c_id}/modules",
        json={
            "title": "Rust",
            "description": "Rust module description.",
            "video_url": "https://example.com/3.mp4",
            "difficulty": "advanced",
            "skill_tag": "rust",
        },
        headers=_auth(token),
    ).json()
    client.delete(f"/courses/{c_id}/modules/{rust_mod['id']}", headers=_auth(token))

    # Unknown tag (e.g. rust) -> 502 and saves nothing
    bad_out = {
        "questions": [
            _llm_question(1, skill_tag="python"),
            _llm_question(2, skill_tag="rust"),
        ]
    }
    fake_llm_client.set_responses([bad_out, bad_out])
    r_bad = client.post(
        f"/courses/{c_id}/onboarding-assessment/generate",
        json={"questions_per_skill": 1},
        headers=_auth(token),
    )
    assert r_bad.status_code == 502
    assert (
        db_session.execute(
            select(Assessment).where(
                Assessment.course_id == c_id, Assessment.ass_type == "onboarding"
            )
        ).scalar_one_or_none()
        is None
    )

    # Valid onboarding generation
    fake_llm_client.set_responses(
        [
            {
                "questions": [
                    _llm_question(1, skill_tag="python"),
                    _llm_question(2, skill_tag="python"),
                    _llm_question(3, skill_tag="sql"),
                    _llm_question(4, skill_tag="sql"),
                ]
            }
        ]
    )
    r_ok = client.post(
        f"/courses/{c_id}/onboarding-assessment/generate",
        json={"questions_per_skill": 2},
        headers=_auth(token),
    )
    assert r_ok.status_code == 201
    data = r_ok.json()
    assert data["pass_percent"] is None
    assert len(data["questions"]) == 4
    assert {q["skill_tag"] for q in data["questions"]} == {"python", "sql"}

    # Test 19: > 50 total questions -> 422 (11 distinct tags * 5 = 55 > 50)
    c2_id = client.post("/courses", json={"title": "Many Tags"}, headers=_auth(token)).json()["id"]
    for i in range(11):
        client.post(
            f"/courses/{c2_id}/modules",
            json={
                "title": f"M{i}",
                "description": "Module description long enough.",
                "video_url": f"https://example.com/{i}.mp4",
                "difficulty": "beginner",
                "skill_tag": f"tag-{i}",
            },
            headers=_auth(token),
        )
    r_limit = client.post(
        f"/courses/{c2_id}/onboarding-assessment/generate",
        json={"questions_per_skill": 5},
        headers=_auth(token),
    )
    assert r_limit.status_code == 422


# Tests 21, 22, 23, 24, 25, 26, 27: Manual creation, GET, pass_percent, publish/unpublish, question CRUD & validation
def test_assessment_and_question_management(client, db_session):
    token, user_a = _register_admin(client)
    course_id, module_id = _create_course_and_module(client, token, skill_tag="python")

    # 21. Empty draft quiz and onboarding creation, 409 on duplicate
    q_resp = client.post(
        f"/courses/{course_id}/modules/{module_id}/quiz", headers=_auth(token)
    )
    assert q_resp.status_code == 201
    quiz_id = q_resp.json()["id"]
    assert (
        client.post(
            f"/courses/{course_id}/modules/{module_id}/quiz", headers=_auth(token)
        ).status_code
        == 409
    )

    onb_resp = client.post(
        f"/courses/{course_id}/onboarding-assessment", headers=_auth(token)
    )
    assert onb_resp.status_code == 201
    onb_id = onb_resp.json()["id"]
    assert (
        client.post(
            f"/courses/{course_id}/onboarding-assessment", headers=_auth(token)
        ).status_code
        == 409
    )

    # 24. Publish with 0 questions -> 422
    assert (
        client.post(f"/assessments/{quiz_id}/publish", headers=_auth(token)).status_code
        == 422
    )

    # 27. Module quiz question without skill_tag gets module's tag
    add_q = client.post(
        f"/assessments/{quiz_id}/questions",
        json=_manual_question_payload(),
        headers=_auth(token),
    )
    assert add_q.status_code == 201
    q1_id = add_q.json()["id"]
    assert add_q.json()["skill_tag"] == "python"

    # 22. GET /assessments/{id} includes correct_option
    fetched = client.get(f"/assessments/{quiz_id}", headers=_auth(token))
    assert fetched.status_code == 200
    assert fetched.json()["questions"][0]["correct_option"] == "B"

    # 23. pass_percent works on draft quiz, 422 on onboarding
    assert (
        client.patch(
            f"/assessments/{quiz_id}", json={"pass_percent": 70}, headers=_auth(token)
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/assessments/{onb_id}", json={"pass_percent": 70}, headers=_auth(token)
        ).status_code
        == 422
    )

    # 25. Patch and delete question work on draft
    patched_q = client.patch(
        f"/questions/{q1_id}",
        json={"question_text": "Updated question text here?"},
        headers=_auth(token),
    )
    assert patched_q.status_code == 200
    assert patched_q.json()["question_text"] == "Updated question text here?"

    add_q2 = client.post(
        f"/assessments/{quiz_id}/questions",
        json=_manual_question_payload(question_text="Second question to delete?"),
        headers=_auth(token),
    ).json()
    assert (
        client.delete(f"/questions/{add_q2['id']}", headers=_auth(token)).status_code
        == 204
    )

    # 26. Question validation failures (422)
    invalid_questions = [
        # < 2 options
        _manual_question_payload(options=[{"key": "A", "text": "Only one"}], correct_option="A"),
        # > 6 options
        _manual_question_payload(
            options=[{"key": str(i), "text": f"Opt {i}"} for i in range(7)],
            correct_option="0",
        ),
        # Duplicate keys
        _manual_question_payload(
            options=[{"key": "A", "text": "One"}, {"key": "A", "text": "Two"}],
            correct_option="A",
        ),
        # Duplicate option texts (case-insensitive)
        _manual_question_payload(
            options=[{"key": "A", "text": "Same"}, {"key": "B", "text": "same"}],
            correct_option="A",
        ),
        # correct_option not among keys
        _manual_question_payload(correct_option="Z"),
        # Module quiz question with different skill_tag
        _manual_question_payload(skill_tag="javascript"),
    ]
    for bad_q in invalid_questions:
        assert (
            client.post(
                f"/assessments/{quiz_id}/questions", json=bad_q, headers=_auth(token)
            ).status_code
            == 422
        )

    # Onboarding question with unknown skill_tag -> 422
    assert (
        client.post(
            f"/assessments/{onb_id}/questions",
            json=_manual_question_payload(skill_tag="unknown-tag"),
            headers=_auth(token),
        ).status_code
        == 422
    )

    # Publish quiz -> 200; modifying pass_percent / questions returns 409
    assert (
        client.post(f"/assessments/{quiz_id}/publish", headers=_auth(token)).status_code
        == 200
    )
    assert (
        client.patch(
            f"/assessments/{quiz_id}", json={"pass_percent": 80}, headers=_auth(token)
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/assessments/{quiz_id}/questions",
            json=_manual_question_payload(),
            headers=_auth(token),
        ).status_code
        == 409
    )
    assert (
        client.patch(
            f"/questions/{q1_id}",
            json={"question_text": "Blocked update?"},
            headers=_auth(token),
        ).status_code
        == 409
    )
    assert (
        client.delete(f"/questions/{q1_id}", headers=_auth(token)).status_code == 409
    )

    # 24. Unpublish works when no attempts exist -> 200, then republish, add attempt -> 409
    assert (
        client.post(f"/assessments/{quiz_id}/unpublish", headers=_auth(token)).status_code
        == 200
    )
    assert (
        client.post(f"/assessments/{quiz_id}/publish", headers=_auth(token)).status_code
        == 200
    )

    learner = _make_user(db_session, organization_id=user_a["organization_id"])
    enrollment = Enrollment(
        organization_id=user_a["organization_id"],
        user_id=learner.id,
        course_id=course_id,
    )
    db_session.add(enrollment)
    db_session.flush()
    attempt = AssessmentAttempt(
        enrollment_id=enrollment.id,
        assessment_id=quiz_id,
        total_score=100,
    )
    db_session.add(attempt)
    db_session.commit()

    assert (
        client.post(f"/assessments/{quiz_id}/unpublish", headers=_auth(token)).status_code
        == 409
    )


# Test 20: Generate rate limit returns 429 after configured number of calls
def test_generate_rate_limit(client, fake_llm_client, monkeypatch):
    monkeypatch.setenv("GENERATE_RATE_LIMIT", "2/hour")
    reset_settings()

    token_a, _ = _register_admin(client, name="Org A", email="rate-a@example.com")
    token_b, _ = _register_admin(client, name="Org B", email="rate-b@example.com")
    course_a, mod_a = _create_course_and_module(client, token_a)
    course_b, mod_b = _create_course_and_module(client, token_b)

    valid_quiz = {"questions": [_llm_question(i) for i in range(1, 6)]}
    valid_onb = {"questions": [_llm_question(1, skill_tag="python"), _llm_question(2, skill_tag="python")]}
    fake_llm_client.set_responses([valid_quiz, valid_quiz, valid_quiz, valid_onb, valid_onb, valid_onb])

    # User A: 2 quiz generate calls succeed, 3rd returns 429
    assert (
        client.post(
            f"/courses/{course_a}/modules/{mod_a}/quiz/generate", headers=_auth(token_a)
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/courses/{course_a}/modules/{mod_a}/quiz/generate", headers=_auth(token_a)
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/courses/{course_a}/modules/{mod_a}/quiz/generate", headers=_auth(token_a)
        ).status_code
        == 429
    )

    # User B has an independent quota; test onboarding generate limit
    assert (
        client.post(
            f"/courses/{course_b}/onboarding-assessment/generate", headers=_auth(token_b)
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/courses/{course_b}/onboarding-assessment/generate", headers=_auth(token_b)
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/courses/{course_b}/onboarding-assessment/generate", headers=_auth(token_b)
        ).status_code
        == 429
    )

    reset_settings()


# Test 28: No log record contains LLM API key, prompt, or transcript during generation
def test_generation_logs_exclude_secrets_prompts_and_transcripts(
    client, fake_llm_client, monkeypatch, caplog
):
    secret_key = "super-secret-api-key-test-28"
    monkeypatch.setenv("LLM_API_KEY", secret_key)
    reset_settings()

    token, _ = _register_admin(client)
    secret_transcript = "CONFIDENTIAL_TRANSCRIPT_BODY_999"
    secret_topic = "CONFIDENTIAL_MODULE_TOPIC_888"

    c = client.post("/courses", json={"title": "Log Course"}, headers=_auth(token)).json()
    m = client.post(
        f"/courses/{c['id']}/modules",
        json={
            "title": "Log Module",
            "description": f"{secret_topic} details for quiz generation.",
            "video_url": "https://example.com/v.mp4",
            "difficulty": "beginner",
            "skill_tag": "python",
            "transcript": secret_transcript,
        },
        headers=_auth(token),
    ).json()

    valid_quiz = {"questions": [_llm_question(i) for i in range(1, 6)]}
    # Retry case (invalid then valid), followed by failing-generation case (provider error)
    fake_llm_client.set_responses(
        ["not-json", valid_quiz, LLMProviderError("APIError status=503")]
    )

    with caplog.at_level(logging.INFO, logger="backend.llm.generators"):
        r_ok = client.post(
            f"/courses/{c['id']}/modules/{m['id']}/quiz/generate",
            headers=_auth(token),
        )
        assert r_ok.status_code == 201

        r_fail = client.post(
            f"/courses/{c['id']}/modules/{m['id']}/quiz/generate",
            headers=_auth(token),
        )
        assert r_fail.status_code == 502

    all_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_key not in all_logs
    assert secret_transcript not in all_logs
    assert secret_topic not in all_logs
    assert "provider=" in all_logs
    assert "model=" in all_logs
    assert "latency_ms=" in all_logs
    assert "outcome=success" in all_logs
    assert "outcome=provider_error" in all_logs
    assert "attempts=2" in all_logs
    reset_settings()
