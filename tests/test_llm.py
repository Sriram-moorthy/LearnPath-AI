"""Unit tests for the LLM layer (Phase 2: FakeLLMClient only)."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from google.genai import errors as genai_errors

from backend.core.config import reset_settings
from backend.llm.circuit_breaker import CircuitBreaker
from backend.llm.client import (
    LLMInvalidOutputError,
    LLMNotConfiguredError,
    LLMProviderError,
    LLMUnavailableError,
)
from backend.llm.fake_client import FakeLLMClient
from backend.llm.gemini_client import GeminiClient
from backend.llm.generators import generate_module_quiz, generate_onboarding_assessment
from backend.llm.prompts import LLMModuleQuizOutput
from backend.main import create_app


def _make_question(
    idx: int,
    *,
    keys=("A", "B", "C", "D"),
    texts=None,
    correct="A",
    skill_tag: str | None = None,
):
    option_texts = texts or [
        f"Answer {idx}A",
        f"Answer {idx}B",
        f"Answer {idx}C",
        f"Answer {idx}D",
    ]
    q = {
        "question_text": f"What is concept {idx} in this module?",
        "options": [{"key": k, "text": t} for k, t in zip(keys, option_texts)],
        "correct_option": correct,
    }
    if skill_tag is not None:
        q["skill_tag"] = skill_tag
    return q


def test_app_starts_without_llm_api_key_and_gemini_reports_not_configured(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_MODEL", "")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    reset_settings()

    app = create_app()
    assert isinstance(app.state.llm_client, GeminiClient)

    with pytest.raises(LLMNotConfiguredError, match="not configured"):
        app.state.llm_client.generate_json("sys", "user", LLMModuleQuizOutput)

    reset_settings()


def test_module_quiz_generation_valid_and_assigns_skill_tag():
    client = FakeLLMClient(
        responses=[
            {
                "questions": [
                    _make_question(1, correct="B"),
                    _make_question(2, correct="C"),
                    _make_question(3, correct="D"),
                ]
            }
        ]
    )

    result = generate_module_quiz(
        client,
        course_title="Python 101",
        module_title="Variables",
        module_description="Learn about Python variables and types.",
        difficulty="beginner",
        skill_tag="  Python   Basics ",
        transcript="Variables store values.",
        question_count=3,
    )

    assert result.attempts == 1
    assert result.llm_model == "fake-gemini-model"
    assert len(result.questions) == 3
    assert all(q.skill_tag == "python basics" for q in result.questions)
    assert all(q.points == 1 for q in result.questions)
    assert [q.correct_option for q in result.questions] == ["B", "C", "D"]


def test_transcript_truncated_to_max_chars(monkeypatch):
    monkeypatch.setenv("TRANSCRIPT_PROMPT_MAX_CHARS", "50")
    reset_settings()

    long_transcript = "A" * 200
    client = FakeLLMClient(
        responses=[{"questions": [_make_question(i) for i in range(1, 4)]}]
    )

    generate_module_quiz(
        client,
        course_title="Course",
        module_title="Module",
        module_description="Description of module topic.",
        difficulty="beginner",
        skill_tag="python",
        transcript=long_transcript,
        question_count=3,
    )

    sent_prompt = client.calls[0]["user_prompt"]
    assert "A" * 50 in sent_prompt
    assert "A" * 51 not in sent_prompt
    reset_settings()


def test_module_quiz_validation_failures():
    bad_payloads = [
        # Wrong question count
        {"questions": [_make_question(1), _make_question(2)]},
        # Wrong option keys order
        {"questions": [_make_question(1, keys=("B", "A", "C", "D")), _make_question(2), _make_question(3)]},
        # Only 3 options
        {"questions": [_make_question(1, keys=("A", "B", "C"), texts=["x", "y", "z"]), _make_question(2), _make_question(3)]},
        # Duplicate option text ignoring case
        {"questions": [_make_question(1, texts=["Same", "same", "Other1", "Other2"]), _make_question(2), _make_question(3)]},
        # correct_option not in A-D
        {"questions": [_make_question(1, correct="E"), _make_question(2), _make_question(3)]},
        # Duplicate question text within assessment
        {"questions": [_make_question(1), _make_question(1), _make_question(3)]},
        # Empty option text
        {"questions": [_make_question(1, texts=["  ", "B", "C", "D"]), _make_question(2), _make_question(3)]},
    ]

    for payload in bad_payloads:
        # 2 copies so retry also gets the bad payload
        client = FakeLLMClient(responses=[payload, payload])
        with pytest.raises(LLMInvalidOutputError):
            generate_module_quiz(
                client,
                course_title="Course",
                module_title="Module",
                module_description="Description of module topic.",
                difficulty="beginner",
                skill_tag="python",
                transcript=None,
                question_count=3,
            )
        assert len(client.calls) == 2


def test_onboarding_generation_valid_and_validation_failures():
    valid_client = FakeLLMClient(
        responses=[
            {
                "questions": [
                    _make_question(1, skill_tag="Python"),
                    _make_question(2, skill_tag="  python "),
                    _make_question(3, skill_tag="sql"),
                    _make_question(4, skill_tag="SQL"),
                ]
            }
        ]
    )

    result = generate_onboarding_assessment(
        valid_client,
        course_title="Backend Path",
        skill_modules={
            "python": [("Intro", "beginner")],
            "sql": [("Queries", "intermediate")],
        },
        questions_per_skill=2,
    )
    assert len(result.questions) == 4
    assert [q.skill_tag for q in result.questions] == ["python", "python", "sql", "sql"]

    # Unknown skill_tag
    unknown_tag = {
        "questions": [
            _make_question(1, skill_tag="python"),
            _make_question(2, skill_tag="docker"),
        ]
    }
    c1 = FakeLLMClient(responses=[unknown_tag, unknown_tag])
    with pytest.raises(LLMInvalidOutputError, match="Unknown skill_tag"):
        generate_onboarding_assessment(
            c1,
            course_title="Backend Path",
            skill_modules={"python": [("Intro", "beginner")], "sql": [("Queries", "beginner")]},
            questions_per_skill=1,
        )

    # Wrong distribution per tag (2 python, 0 sql)
    imbalanced = {
        "questions": [
            _make_question(1, skill_tag="python"),
            _make_question(2, skill_tag="python"),
        ]
    }
    c2 = FakeLLMClient(responses=[imbalanced, imbalanced])
    with pytest.raises(LLMInvalidOutputError, match="Expected 1 questions for skill_tag"):
        generate_onboarding_assessment(
            c2,
            course_title="Backend Path",
            skill_modules={"python": [("Intro", "beginner")], "sql": [("Queries", "beginner")]},
            questions_per_skill=1,
        )


def test_retry_succeeds_on_second_attempt_after_invalid_output():
    valid_payload = {"questions": [_make_question(i) for i in range(1, 4)]}

    # Invalid output once, then valid
    client1 = FakeLLMClient(responses=["not-json", valid_payload])
    res1 = generate_module_quiz(
        client1,
        course_title="Course",
        module_title="Module",
        module_description="Description of module topic.",
        difficulty="beginner",
        skill_tag="python",
        transcript=None,
        question_count=3,
    )
    assert res1.attempts == 2
    assert len(client1.calls) == 2

    # Provider error is NOT retried at generator level
    client2 = FakeLLMClient(responses=[LLMProviderError("TimeoutError"), valid_payload])
    with pytest.raises(LLMProviderError):
        generate_module_quiz(
            client2,
            course_title="Course",
            module_title="Module",
            module_description="Description of module topic.",
            difficulty="beginner",
            skill_tag="python",
            transcript=None,
            question_count=3,
        )
    assert len(client2.calls) == 1

    # Not configured -> no retry
    client4 = FakeLLMClient(not_configured=True)
    with pytest.raises(LLMNotConfiguredError):
        generate_module_quiz(
            client4,
            course_title="Course",
            module_title="Module",
            module_description="Description of module topic.",
            difficulty="beginner",
            skill_tag="python",
            transcript=None,
            question_count=3,
        )
    assert len(client4.calls) == 1


def _make_api_error(code: int, *, retry_after: str | None = None) -> genai_errors.APIError:
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    resp = SimpleNamespace(headers=headers, status_code=code)
    return genai_errors.APIError(code, {"error": {"message": "err"}}, resp)


class _FakeClockAndSleep:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _make_fake_sdk_factory(outcomes: list):
    calls = []

    class _FakeModels:
        def generate_content(self, **kwargs):
            calls.append(kwargs)
            item = outcomes.pop(0)
            if isinstance(item, Exception):
                raise item
            return SimpleNamespace(text=item)

    class _FakeSDK:
        def __init__(self, **kwargs):
            self.models = _FakeModels()

    return (lambda **kwargs: _FakeSDK(**kwargs)), calls


def test_gemini_retry_429_and_5xx_then_success(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("LLM_BACKOFF_BASE_SECONDS", "1")
    monkeypatch.setenv("LLM_BACKOFF_MAX_TOTAL_SECONDS", "20")
    reset_settings()

    cs = _FakeClockAndSleep()
    valid_json = json.dumps({"questions": [_make_question(i) for i in range(1, 4)]})
    factory, sdk_calls = _make_fake_sdk_factory(
        [_make_api_error(429), _make_api_error(503), valid_json]
    )
    client = GeminiClient(
        sleep=cs.sleep,
        clock=cs.clock,
        jitter=lambda a, b: 0.25,
        client_factory=factory,
    )

    out = client.generate_json("sys", "user", LLMModuleQuizOutput)
    assert len(out.questions) == 3
    assert len(sdk_calls) == 3
    assert cs.sleeps == [1.25, 2.25]
    reset_settings()


def test_gemini_retry_after_honored_and_budget_exceeded(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("LLM_BACKOFF_BASE_SECONDS", "1")
    monkeypatch.setenv("LLM_BACKOFF_MAX_TOTAL_SECONDS", "10")
    reset_settings()

    # Retry-After=5 honored (within 10s budget)
    cs1 = _FakeClockAndSleep()
    valid_json = json.dumps({"questions": [_make_question(i) for i in range(1, 4)]})
    factory1, calls1 = _make_fake_sdk_factory(
        [_make_api_error(429, retry_after="5"), valid_json]
    )
    client1 = GeminiClient(
        sleep=cs1.sleep,
        clock=cs1.clock,
        jitter=lambda a, b: 0.0,
        client_factory=factory1,
    )
    out = client1.generate_json("sys", "user", LLMModuleQuizOutput)
    assert len(out.questions) == 3
    assert cs1.sleeps == [5.0]
    assert len(calls1) == 2

    # Retry-After=15 exceeds 10s budget -> does not sleep, raises immediately
    cs2 = _FakeClockAndSleep()
    factory2, calls2 = _make_fake_sdk_factory(
        [_make_api_error(429, retry_after="15")]
    )
    client2 = GeminiClient(
        sleep=cs2.sleep,
        clock=cs2.clock,
        jitter=lambda a, b: 0.0,
        client_factory=factory2,
    )
    with pytest.raises(LLMProviderError, match="status=429"):
        client2.generate_json("sys", "user", LLMModuleQuizOutput)
    assert cs2.sleeps == []
    assert len(calls2) == 1
    reset_settings()


def test_gemini_timeout_and_non_429_4xx_not_retried(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "gemini-2.5-flash")
    reset_settings()

    for err in [TimeoutError("timed out"), _make_api_error(400)]:
        cs = _FakeClockAndSleep()
        factory, calls = _make_fake_sdk_factory([err])
        client = GeminiClient(
            sleep=cs.sleep,
            clock=cs.clock,
            jitter=lambda a, b: 0.0,
            client_factory=factory,
        )
        with pytest.raises(LLMProviderError):
            client.generate_json("sys", "user", LLMModuleQuizOutput)
        assert cs.sleeps == []
        assert len(calls) == 1
    reset_settings()


def test_circuit_breaker_opens_ignores_invalid_output_and_closes():
    cs = _FakeClockAndSleep()
    breaker = CircuitBreaker(failure_threshold=3, cooldown_seconds=60.0, clock=cs.clock)
    valid_payload = {"questions": [_make_question(i) for i in range(1, 4)]}

    # Invalid output failures do NOT count toward opening the breaker
    invalid_client = FakeLLMClient(
        responses=["bad", "bad", "bad", "bad"],
        circuit_breaker=breaker,
    )
    for _ in range(2):
        with pytest.raises(LLMInvalidOutputError):
            generate_module_quiz(
                invalid_client,
                course_title="C",
                module_title="M",
                module_description="Description of module topic.",
                difficulty="beginner",
                skill_tag="python",
                transcript=None,
                question_count=3,
            )
    assert breaker.state == "closed"
    assert breaker.consecutive_failures == 0

    # 3 consecutive provider failures open the breaker
    fail_client = FakeLLMClient(
        responses=[
            LLMProviderError("APIError status=503"),
            LLMProviderError("APIError status=503"),
            LLMProviderError("TimeoutError"),
            LLMProviderError("APIError status=503"),  # trial 1 fails -> reopens
            valid_payload,  # trial 2 succeeds -> closes
        ],
        circuit_breaker=breaker,
    )
    for _ in range(3):
        with pytest.raises(LLMProviderError):
            generate_module_quiz(
                fail_client,
                course_title="C",
                module_title="M",
                module_description="Description of module topic.",
                difficulty="beginner",
                skill_tag="python",
                transcript=None,
                question_count=3,
            )
    assert breaker.state == "open"
    assert len(fail_client.calls) == 3

    # While open -> raises LLMUnavailableError immediately without calling client
    with pytest.raises(LLMUnavailableError):
        generate_module_quiz(
            fail_client,
            course_title="C",
            module_title="M",
            module_description="Description of module topic.",
            difficulty="beginner",
            skill_tag="python",
            transcript=None,
            question_count=3,
        )
    assert len(fail_client.calls) == 3

    # Advance past cooldown -> 1 trial call allowed; fails -> reopens
    cs.now += 60.0
    with pytest.raises(LLMProviderError):
        generate_module_quiz(
            fail_client,
            course_title="C",
            module_title="M",
            module_description="Description of module topic.",
            difficulty="beginner",
            skill_tag="python",
            transcript=None,
            question_count=3,
        )
    assert breaker.state == "open"
    assert len(fail_client.calls) == 4

    # Advance past cooldown again -> trial succeeds -> breaker closes
    cs.now += 60.0
    res = generate_module_quiz(
        fail_client,
        course_title="C",
        module_title="M",
        module_description="Description of module topic.",
        difficulty="beginner",
        skill_tag="python",
        transcript=None,
        question_count=3,
    )
    assert len(res.questions) == 3
    assert breaker.state == "closed"
    assert breaker.consecutive_failures == 0


def test_logging_does_not_contain_api_key(monkeypatch, caplog):
    secret_key = "super-secret-gemini-key-do-not-log"
    monkeypatch.setenv("LLM_API_KEY", secret_key)
    reset_settings()

    valid_payload = {"questions": [_make_question(i) for i in range(1, 4)]}
    client = FakeLLMClient(responses=[valid_payload, LLMProviderError("APIError status=503"), LLMProviderError("APIError status=503")])

    secret_transcript = "TOP_SECRET_TRANSCRIPT_TEXT_XYZ"
    with caplog.at_level(logging.INFO, logger="backend.llm.generators"):
        generate_module_quiz(
            client,
            course_title="Course",
            module_title="Module",
            module_description="Description of module topic.",
            difficulty="beginner",
            skill_tag="python",
            transcript=secret_transcript,
            question_count=3,
        )

        with pytest.raises(LLMProviderError):
            generate_module_quiz(
                client,
                course_title="Course",
                module_title="Module",
                module_description="Description of module topic.",
                difficulty="beginner",
                skill_tag="python",
                transcript=secret_transcript,
                question_count=3,
            )

    all_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_key not in all_logs
    assert secret_transcript not in all_logs
    assert "provider=fake" in all_logs
    assert "model=fake-gemini-model" in all_logs
    assert "latency_ms=" in all_logs
    assert "outcome=success" in all_logs
    assert "attempts=" in all_logs
    reset_settings()
