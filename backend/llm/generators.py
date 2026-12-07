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
    LLMPathOutput,
    PATH_SYSTEM_PROMPT,
    build_module_quiz_prompt,
    build_onboarding_prompt,
    build_path_prompt,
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


@dataclass(frozen=True)
class ModuleInfo:
    id: int
    title: str
    description: str | None
    difficulty: str
    skill_tag: str
    duration_minutes: int | None
    order_index: int


@dataclass(frozen=True)
class PathItemResult:
    module_id: int
    position: int | None
    is_skipped: bool
    reason: str | None


@dataclass(frozen=True)
class PathGenerationResult:
    items: list[PathItemResult]
    fallback_used: bool
    llm_model: str | None
    latency_ms: int | None
    raw_response: dict | None


def _build_fallback_path(modules: list[ModuleInfo]) -> list[PathItemResult]:
    sorted_mods = sorted(modules, key=lambda m: m.order_index)
    return [
        PathItemResult(module_id=m.id, position=i + 1, is_skipped=False, reason=None)
        for i, m in enumerate(sorted_mods)
    ]


def _validate_path_output(
    output: LLMPathOutput,
    *,
    module_ids: set[int],
    skill_scores: dict[str, int],
    module_skill_map: dict[int, str],
    skip_threshold: int,
) -> list[PathItemResult]:
    seen_ids: set[int] = set()
    for item in output.items:
        if item.module_id not in module_ids:
            raise LLMInvalidOutputError(f"Unknown module_id {item.module_id!r} in LLM output")
        if item.module_id in seen_ids:
            raise LLMInvalidOutputError(f"Duplicate module_id {item.module_id!r} in LLM output")
        seen_ids.add(item.module_id)

    missing = module_ids - seen_ids
    if missing:
        raise LLMInvalidOutputError(f"Missing module(s) in LLM output: {sorted(missing)}")

    placed = [item for item in output.items if not item.skip]
    skipped = [item for item in output.items if item.skip]

    for item in placed:
        if item.position is None:
            raise LLMInvalidOutputError(
                f"Placed module_id {item.module_id!r} must have a non-null position"
            )

    for item in skipped:
        if item.position is not None:
            raise LLMInvalidOutputError(
                f"Skipped module_id {item.module_id!r} must have position null"
            )

    seen_positions: set[int] = set()
    for item in placed:
        pos = item.position
        assert pos is not None
        if pos in seen_positions:
            raise LLMInvalidOutputError(f"Duplicate position {pos!r} in LLM output")
        seen_positions.add(pos)
    n = len(placed)
    if n == 0:
        raise LLMInvalidOutputError("At least one module must be placed (not skipped)")
    expected_positions = set(range(1, n + 1))
    if seen_positions != expected_positions:
        raise LLMInvalidOutputError(
            f"Positions must be exactly 1..{n}, got {sorted(seen_positions)}"
        )

    for item in skipped:
        skill = module_skill_map[item.module_id]
        score = skill_scores.get(skill, 0)
        if score < skip_threshold:
            raise LLMInvalidOutputError(
                f"Module {item.module_id!r} (skill={skill!r}, score={score}%) "
                f"cannot be skipped: score below threshold {skip_threshold}%"
            )

    for item in output.items:
        trimmed = item.reason.strip()
        if not trimmed:
            raise LLMInvalidOutputError(f"Empty reason for module_id {item.module_id!r}")
        if len(trimmed) > 300:
            raise LLMInvalidOutputError(
                f"Reason for module_id {item.module_id!r} exceeds 300 characters"
            )

    return [
        PathItemResult(
            module_id=item.module_id,
            position=item.position,
            is_skipped=item.skip,
            reason=item.reason.strip(),
        )
        for item in output.items
    ]


def generate_learning_path(
    client: LLMClient,
    *,
    skill_scores: dict[str, int],
    modules: list[ModuleInfo],
    skip_threshold: int | None = None,
    circuit_breaker: CircuitBreaker | None = None,
) -> PathGenerationResult:
    settings = get_settings()
    if skip_threshold is None:
        skip_threshold = settings.path_skip_score_threshold

    module_ids = {m.id for m in modules}
    module_skill_map = {m.id: m.skill_tag for m in modules}

    breaker = circuit_breaker if circuit_breaker is not None else getattr(client, "circuit_breaker", None)
    start = time.monotonic()

    if breaker is not None:
        try:
            breaker.before_call()
        except LLMUnavailableError:
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "LLM generation skipped provider=%s model=%s latency_ms=%d "
                "outcome=circuit_open attempts=0 operation=learning_path",
                client.provider_name,
                client.model_name,
                latency_ms,
            )
            return PathGenerationResult(
                items=_build_fallback_path(modules),
                fallback_used=True,
                llm_model=None,
                latency_ms=None,
                raw_response=None,
            )

    if not client.is_configured:
        latency_ms = int((time.monotonic() - start) * 1000)
        logger.warning(
            "LLM generation skipped provider=%s model=%s latency_ms=%d "
            "outcome=not_configured attempts=0 operation=learning_path",
            client.provider_name,
            client.model_name,
            latency_ms,
        )
        return PathGenerationResult(
            items=_build_fallback_path(modules),
            fallback_used=True,
            llm_model=None,
            latency_ms=None,
            raw_response=None,
        )

    max_attempts = 1 + max(0, settings.llm_max_retries)
    modules_data = [
        {
            "id": m.id,
            "title": m.title,
            "description": m.description,
            "difficulty": m.difficulty,
            "skill_tag": m.skill_tag,
            "duration_minutes": m.duration_minutes,
        }
        for m in modules
    ]
    user_prompt = build_path_prompt(
        skill_scores=skill_scores,
        modules=modules_data,
        skip_threshold=skip_threshold,
    )

    llm_model: str | None = client.model_name
    latency_ms: int | None = None
    raw_response: dict | None = None
    last_raw_output: LLMPathOutput | None = None

    for attempt in range(1, max_attempts + 1):
        try:
            raw_output = client.generate_json(PATH_SYSTEM_PROMPT, user_prompt, LLMPathOutput)
            last_raw_output = raw_output
            validated_items = _validate_path_output(
                raw_output,
                module_ids=module_ids,
                skill_scores=skill_scores,
                module_skill_map=module_skill_map,
                skip_threshold=skip_threshold,
            )
            if breaker is not None:
                breaker.record_success()
            latency_ms = int((time.monotonic() - start) * 1000)
            raw_response = raw_output.model_dump()
            logger.info(
                "LLM generation completed provider=%s model=%s latency_ms=%d "
                "outcome=success attempts=%d operation=learning_path",
                client.provider_name,
                client.model_name,
                latency_ms,
                attempt,
            )
            return PathGenerationResult(
                items=validated_items,
                fallback_used=False,
                llm_model=llm_model,
                latency_ms=latency_ms,
                raw_response=raw_response,
            )
        except LLMNotConfiguredError:
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "LLM generation failed provider=%s model=%s latency_ms=%d "
                "outcome=not_configured attempts=%d operation=learning_path",
                client.provider_name,
                client.model_name,
                latency_ms,
                attempt,
            )
            break
        except LLMProviderError as exc:
            if breaker is not None:
                breaker.record_provider_failure()
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "LLM generation failed provider=%s model=%s latency_ms=%d "
                "outcome=provider_error attempts=%d error_class=%s detail=%s operation=learning_path",
                client.provider_name,
                client.model_name,
                latency_ms,
                attempt,
                type(exc).__name__,
                str(exc),
            )
            break
        except LLMInvalidOutputError as exc:
            if last_raw_output is not None:
                raw_response = last_raw_output.model_dump()
            if attempt < max_attempts:
                continue
            if breaker is not None:
                breaker.record_invalid_output()
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "LLM generation failed provider=%s model=%s latency_ms=%d "
                "outcome=invalid_output attempts=%d error_class=%s operation=learning_path",
                client.provider_name,
                client.model_name,
                latency_ms,
                attempt,
                type(exc).__name__,
            )
            break

    if latency_ms is None:
        latency_ms = int((time.monotonic() - start) * 1000)

    return PathGenerationResult(
        items=_build_fallback_path(modules),
        fallback_used=True,
        llm_model=llm_model,
        latency_ms=latency_ms,
        raw_response=raw_response,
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
