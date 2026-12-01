"""Quiz and onboarding generation with strict output validation and retries."""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from dataclasses import dataclass

from backend.core.config import get_settings
from backend.llm.circuit_breaker import CircuitBreaker
from backend.llm.client import (
    LLMClient,
    LLMInvalidOutputError,
    LLMNotConfiguredError,
    LLMProviderError,
    LLMUnavailableError,
)
from backend.llm.prompts import (
    SYSTEM_PROMPT,
    LLMModuleQuizOutput,
    LLMOnboardingOutput,
    LLMOptionOutput,
    build_module_quiz_prompt,
    build_onboarding_prompt,
)

logger = logging.getLogger(__name__)

EXPECTED_OPTION_KEYS = ["A", "B", "C", "D"]


@dataclass(frozen=True)
class GeneratedQuestion:
    question_text: str
    options: list[dict[str, str]]
    correct_option: str
    skill_tag: str
    points: int = 1


@dataclass(frozen=True)
class GenerationResult:
    questions: list[GeneratedQuestion]
    llm_model: str | None
    latency_ms: int
    attempts: int


def _normalize_skill_tag(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.strip().lower())


def _validate_single_question(
    *,
    question_text: str,
    options: list[LLMOptionOutput],
    correct_option: str,
    seen_texts: set[str],
) -> tuple[str, list[dict[str, str]], str]:
    text_clean = question_text.strip()
    if len(text_clean) < 5 or len(text_clean) > 1000:
        raise LLMInvalidOutputError("Question text length must be between 5 and 1000")

    text_key = text_clean.lower()
    if text_key in seen_texts:
        raise LLMInvalidOutputError("Duplicate question text in generated assessment")
    seen_texts.add(text_key)

    if len(options) != 4:
        raise LLMInvalidOutputError("Each question must have exactly 4 options")

    keys = [opt.key.strip() for opt in options]
    if keys != EXPECTED_OPTION_KEYS:
        raise LLMInvalidOutputError("Options must have keys A, B, C, D in order")

    cleaned_options: list[dict[str, str]] = []
    seen_option_texts: set[str] = set()
    for key, opt in zip(keys, options, strict=True):
        opt_text = opt.text.strip()
        if not opt_text or len(opt_text) > 500:
            raise LLMInvalidOutputError("Option text must be non-empty and at most 500 characters")
        opt_lower = opt_text.lower()
        if opt_lower in seen_option_texts:
            raise LLMInvalidOutputError("Option texts within a question must be unique")
        seen_option_texts.add(opt_lower)
        cleaned_options.append({"key": key, "text": opt_text})

    correct = correct_option.strip()
    if correct not in EXPECTED_OPTION_KEYS:
        raise LLMInvalidOutputError("correct_option must be one of A, B, C, D")

    return text_clean, cleaned_options, correct


def _validate_module_quiz_output(
    output: LLMModuleQuizOutput,
    *,
    expected_count: int,
    module_skill_tag: str,
) -> list[GeneratedQuestion]:
    if len(output.questions) != expected_count:
        raise LLMInvalidOutputError(
            f"Expected {expected_count} questions, got {len(output.questions)}"
        )

    normalized_tag = _normalize_skill_tag(module_skill_tag)
    seen_texts: set[str] = set()
    validated: list[GeneratedQuestion] = []
    for q in output.questions:
        text_clean, cleaned_options, correct = _validate_single_question(
            question_text=q.question_text,
            options=q.options,
            correct_option=q.correct_option,
            seen_texts=seen_texts,
        )
        validated.append(
            GeneratedQuestion(
                question_text=text_clean,
                options=cleaned_options,
                correct_option=correct,
                skill_tag=normalized_tag,
                points=1,
            )
        )
    return validated


def _validate_onboarding_output(
    output: LLMOnboardingOutput,
    *,
    allowed_tags: set[str],
    questions_per_skill: int,
) -> list[GeneratedQuestion]:
    expected_total = len(allowed_tags) * questions_per_skill
    if len(output.questions) != expected_total:
        raise LLMInvalidOutputError(
            f"Expected {expected_total} questions, got {len(output.questions)}"
        )

    seen_texts: set[str] = set()
    tag_counts: Counter[str] = Counter()
    validated: list[GeneratedQuestion] = []

    for q in output.questions:
        tag = _normalize_skill_tag(q.skill_tag)
        if tag not in allowed_tags:
            raise LLMInvalidOutputError(f"Unknown skill_tag in LLM output: {tag!r}")
        text_clean, cleaned_options, correct = _validate_single_question(
            question_text=q.question_text,
            options=q.options,
            correct_option=q.correct_option,
            seen_texts=seen_texts,
        )
        tag_counts[tag] += 1
        validated.append(
            GeneratedQuestion(
                question_text=text_clean,
                options=cleaned_options,
                correct_option=correct,
                skill_tag=tag,
                points=1,
            )
        )

    for tag in allowed_tags:
        if tag_counts[tag] != questions_per_skill:
            raise LLMInvalidOutputError(
                f"Expected {questions_per_skill} questions for skill_tag {tag!r}, got {tag_counts[tag]}"
            )

    return validated


def _run_with_retries(
    *,
    client: LLMClient,
    system_prompt: str,
    user_prompt: str,
    response_model,
    validator,
    circuit_breaker: CircuitBreaker | None = None,
) -> GenerationResult:
    settings = get_settings()
    breaker = circuit_breaker if circuit_breaker is not None else getattr(client, "circuit_breaker", None)
    max_attempts = 1 + max(0, settings.llm_max_retries)
    start = time.monotonic()

    if breaker is not None:
        try:
            breaker.before_call()
        except LLMUnavailableError:
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "LLM generation skipped provider=%s model=%s latency_ms=%d outcome=circuit_open attempts=0",
                client.provider_name,
                client.model_name,
                latency_ms,
            )
            raise

    last_error: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            raw_output = client.generate_json(system_prompt, user_prompt, response_model)
            questions = validator(raw_output)
            if breaker is not None:
                breaker.record_success()
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.info(
                "LLM generation completed provider=%s model=%s latency_ms=%d outcome=success attempts=%d",
                client.provider_name,
                client.model_name,
                latency_ms,
                attempt,
            )
            return GenerationResult(
                questions=questions,
                llm_model=client.model_name,
                latency_ms=latency_ms,
                attempts=attempt,
            )
        except LLMNotConfiguredError:
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "LLM generation failed provider=%s model=%s latency_ms=%d outcome=not_configured attempts=%d",
                client.provider_name,
                client.model_name,
                latency_ms,
                attempt,
            )
            raise
        except LLMProviderError as exc:
            if breaker is not None:
                breaker.record_provider_failure()
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "LLM generation failed provider=%s model=%s latency_ms=%d outcome=provider_error attempts=%d error_class=%s detail=%s",
                client.provider_name,
                client.model_name,
                latency_ms,
                attempt,
                type(exc).__name__,
                str(exc),
            )
            raise
        except LLMInvalidOutputError as exc:
            last_error = exc
            if attempt < max_attempts:
                continue
            if breaker is not None:
                breaker.record_invalid_output()
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "LLM generation failed provider=%s model=%s latency_ms=%d outcome=invalid_output attempts=%d error_class=%s",
                client.provider_name,
                client.model_name,
                latency_ms,
                attempt,
                type(exc).__name__,
            )
            raise

    assert last_error is not None
    raise last_error


def generate_module_quiz(
    client: LLMClient,
    *,
    course_title: str,
    module_title: str,
    module_description: str,
    difficulty: str,
    skill_tag: str,
    transcript: str | None,
    question_count: int,
    circuit_breaker: CircuitBreaker | None = None,
) -> GenerationResult:
    settings = get_settings()
    user_prompt = build_module_quiz_prompt(
        course_title=course_title,
        module_title=module_title,
        module_description=module_description,
        difficulty=difficulty,
        skill_tag=_normalize_skill_tag(skill_tag),
        transcript=transcript,
        question_count=question_count,
        transcript_max_chars=settings.transcript_prompt_max_chars,
    )
    return _run_with_retries(
        client=client,
        system_prompt=SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=LLMModuleQuizOutput,
        validator=lambda out: _validate_module_quiz_output(
            out,
            expected_count=question_count,
            module_skill_tag=skill_tag,
        ),
        circuit_breaker=circuit_breaker,
    )


def generate_onboarding_assessment(
    client: LLMClient,
    *,
    course_title: str,
    skill_modules: dict[str, list[tuple[str, str]]],
    questions_per_skill: int,
    circuit_breaker: CircuitBreaker | None = None,
) -> GenerationResult:
    normalized_skill_modules: dict[str, list[tuple[str, str]]] = {}
    for raw_tag, mods in skill_modules.items():
        tag = _normalize_skill_tag(raw_tag)
        normalized_skill_modules.setdefault(tag, []).extend(mods)

    allowed_tags = set(normalized_skill_modules.keys())
    user_prompt = build_onboarding_prompt(
        course_title=course_title,
        skill_modules=normalized_skill_modules,
        questions_per_skill=questions_per_skill,
    )
    return _run_with_retries(
        client=client,
        system_prompt=SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=LLMOnboardingOutput,
        validator=lambda out: _validate_onboarding_output(
            out,
            allowed_tags=allowed_tags,
            questions_per_skill=questions_per_skill,
        ),
        circuit_breaker=circuit_breaker,
    )
