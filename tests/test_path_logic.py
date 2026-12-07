"""Phase 1 unit tests: path logic (no endpoints).

Covers spec tests 5-9 and the logging part of test 19.
All tests are pure unit tests — no database required.
"""

from __future__ import annotations

import logging

import pytest

from backend.llm.circuit_breaker import CircuitBreaker
from backend.llm.client import LLMInvalidOutputError, LLMProviderError
from backend.llm.fake_client import FakeLLMClient
from backend.llm.generators import (
    ModuleInfo,
    PathGenerationResult,
    PathItemResult,
    _build_fallback_path,
    _validate_path_output,
    generate_learning_path,
)
from backend.llm.prompts import (
    LLMPathItemOutput,
    LLMPathOutput,
    build_path_prompt,
)

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

_MOD1 = ModuleInfo(
    id=1,
    title="Python Basics",
    description="Introduction to Python",
    difficulty="beginner",
    skill_tag="python",
    duration_minutes=30,
    order_index=1,
)
_MOD2 = ModuleInfo(
    id=2,
    title="Python OOP",
    description="Object-oriented Python",
    difficulty="intermediate",
    skill_tag="python",
    duration_minutes=45,
    order_index=2,
)
_MOD3 = ModuleInfo(
    id=3,
    title="SQL Basics",
    description="Introduction to SQL",
    difficulty="beginner",
    skill_tag="sql",
    duration_minutes=30,
    order_index=3,
)
_MODULES = [_MOD1, _MOD2, _MOD3]

# python: 60 (below threshold 80, cannot skip)
# sql:    85 (above threshold 80, can skip)
_SKILL_SCORES: dict[str, int] = {"python": 60, "sql": 85}
_THRESHOLD = 80

# A fully valid LLM response: sql module skipped, python modules placed 1,2.
_VALID_RESPONSE = {
    "items": [
        {
            "module_id": 3,
            "position": None,
            "skip": True,
            "reason": "SQL score is high enough to skip this introductory module",
        },
        {
            "module_id": 1,
            "position": 1,
            "skip": False,
            "reason": "Start with Python basics to build a solid foundation",
        },
        {
            "module_id": 2,
            "position": 2,
            "skip": False,
            "reason": "Progress to OOP once the basics are in place",
        },
    ]
}


def _item(module_id: int, position, skip: bool, reason: str) -> dict:
    return {"module_id": module_id, "position": position, "skip": skip, "reason": reason}


def _two(response: dict | LLMInvalidOutputError) -> list:
    """Return two copies of the response for scripting a client with one retry."""
    return [response, response]


# ---------------------------------------------------------------------------
# Test 5: build_path_prompt — scores, titles, no transcript, no video URL
# ---------------------------------------------------------------------------

class TestBuildPathPrompt:
    def test_contains_skill_scores(self):
        prompt = build_path_prompt(
            skill_scores={"python": 60, "sql": 85},
            modules=[
                {"id": 1, "title": "Python Basics", "description": None,
                 "difficulty": "beginner", "skill_tag": "python", "duration_minutes": 30},
            ],
            skip_threshold=80,
        )
        assert "python" in prompt
        assert "60%" in prompt
        assert "sql" in prompt
        assert "85%" in prompt

    def test_contains_module_titles(self):
        prompt = build_path_prompt(
            skill_scores={"python": 60},
            modules=[
                {"id": 1, "title": "Python Basics", "description": "Learn Python",
                 "difficulty": "beginner", "skill_tag": "python", "duration_minutes": 30},
                {"id": 2, "title": "Advanced SQL", "description": None,
                 "difficulty": "advanced", "skill_tag": "sql", "duration_minutes": None},
            ],
            skip_threshold=80,
        )
        assert "Python Basics" in prompt
        assert "Advanced SQL" in prompt

    def test_contains_skip_threshold(self):
        prompt = build_path_prompt(
            skill_scores={},
            modules=[
                {"id": 1, "title": "M", "description": None,
                 "difficulty": "beginner", "skill_tag": "x", "duration_minutes": None},
            ],
            skip_threshold=75,
        )
        assert "75%" in prompt

    def test_no_transcript_or_content_url(self):
        # ModuleInfo and the dict passed to build_path_prompt deliberately exclude
        # content_text and content_url, so they cannot appear in the prompt.
        prompt = build_path_prompt(
            skill_scores={"python": 60},
            modules=[
                {"id": 1, "title": "Python Basics", "description": "Description",
                 "difficulty": "beginner", "skill_tag": "python", "duration_minutes": 30},
            ],
            skip_threshold=80,
        )
        assert "content_url" not in prompt
        assert "content_text" not in prompt
        assert "transcript" not in prompt

    def test_data_blocks_are_clearly_delimited(self):
        prompt = build_path_prompt(
            skill_scores={"python": 60},
            modules=[
                {"id": 1, "title": "M", "description": None,
                 "difficulty": "beginner", "skill_tag": "python", "duration_minutes": None},
            ],
            skip_threshold=80,
        )
        assert "LEARNER SKILL SCORES" in prompt
        assert "COURSE MODULES" in prompt

    def test_generate_learning_path_sends_scores_and_titles_in_prompt(self):
        client = FakeLLMClient(responses=[_VALID_RESPONSE])
        generate_learning_path(
            client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
        )
        assert len(client.calls) == 1
        user_prompt = client.calls[0]["user_prompt"]
        assert "python" in user_prompt
        assert "60%" in user_prompt
        assert "sql" in user_prompt
        assert "85%" in user_prompt
        assert "Python Basics" in user_prompt
        assert "Python OOP" in user_prompt
        assert "SQL Basics" in user_prompt
        assert "content_url" not in user_prompt
        assert "content_text" not in user_prompt


# ---------------------------------------------------------------------------
# Test 6: skip-threshold rule (via _validate_path_output)
# ---------------------------------------------------------------------------

class TestSkipThreshold:
    def _make_output(self, items: list[dict]) -> LLMPathOutput:
        return LLMPathOutput(
            items=[LLMPathItemOutput(**i) for i in items]
        )

    def _ids(self):
        return {m.id for m in _MODULES}

    def _skill_map(self):
        return {m.id: m.skill_tag for m in _MODULES}

    def test_skip_at_threshold_is_accepted(self):
        # score == threshold (exactly 80) → skip allowed
        output = self._make_output([
            _item(3, None, True, "SQL at threshold, can skip"),
            _item(1, 1, False, "Start with Python basics"),
            _item(2, 2, False, "Progress to OOP"),
        ])
        items = _validate_path_output(
            output,
            module_ids=self._ids(),
            skill_scores={"python": 60, "sql": 80},
            module_skill_map=self._skill_map(),
            skip_threshold=80,
        )
        skipped = [i for i in items if i.is_skipped]
        assert len(skipped) == 1
        assert skipped[0].module_id == 3

    def test_skip_above_threshold_is_accepted(self):
        # score > threshold → skip allowed
        output = self._make_output([
            _item(3, None, True, "SQL score above threshold"),
            _item(1, 1, False, "Python foundation"),
            _item(2, 2, False, "Python OOP"),
        ])
        items = _validate_path_output(
            output,
            module_ids=self._ids(),
            skill_scores={"python": 50, "sql": 95},
            module_skill_map=self._skill_map(),
            skip_threshold=80,
        )
        assert any(i.is_skipped and i.module_id == 3 for i in items)

    def test_skip_below_threshold_is_rejected(self):
        # score < threshold → cannot skip
        output = self._make_output([
            _item(3, None, True, "SQL below threshold, trying to skip"),
            _item(1, 1, False, "Python foundation"),
            _item(2, 2, False, "Python OOP"),
        ])
        with pytest.raises(LLMInvalidOutputError, match="cannot be skipped"):
            _validate_path_output(
                output,
                module_ids=self._ids(),
                skill_scores={"python": 50, "sql": 79},
                module_skill_map=self._skill_map(),
                skip_threshold=80,
            )

    def test_missing_tag_counts_as_zero(self):
        # skill_tag not in scores → score treated as 0 → cannot skip (0 < 80)
        output = self._make_output([
            _item(1, None, True, "Missing tag module, trying to skip"),
            _item(2, 1, False, "Python OOP"),
            _item(3, 2, False, "SQL Basics"),
        ])
        with pytest.raises(LLMInvalidOutputError, match="cannot be skipped"):
            _validate_path_output(
                output,
                module_ids=self._ids(),
                skill_scores={"sql": 90},  # "python" missing → score=0
                module_skill_map=self._skill_map(),
                skip_threshold=80,
            )

    def test_skip_via_generate_learning_path_above_threshold_accepted(self):
        # End-to-end: sql (85 >= 80) skipped → valid result, fallback_used=False
        client = FakeLLMClient(responses=[_VALID_RESPONSE])
        result = generate_learning_path(
            client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
        )
        assert result.fallback_used is False
        skipped = [i for i in result.items if i.is_skipped]
        assert len(skipped) == 1
        assert skipped[0].module_id == 3

    def test_skip_via_generate_learning_path_below_threshold_leads_to_fallback(self):
        # LLM tries to skip a module below threshold → retry → fallback
        bad_skip = {
            "items": [
                _item(1, None, True, "Trying to skip python below threshold"),
                _item(2, 1, False, "Python OOP"),
                _item(3, 2, False, "SQL Basics"),
            ]
        }
        client = FakeLLMClient(responses=_two(bad_skip))
        result = generate_learning_path(
            client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
        )
        assert result.fallback_used is True
        assert len(client.calls) == 2  # original + one retry


# ---------------------------------------------------------------------------
# Test 7: parametrized invalid LLM outputs → retry once → fallback
# ---------------------------------------------------------------------------

def _two_responses(r):
    return [r, r]


@pytest.mark.parametrize(
    "responses,desc",
    [
        # bad JSON: FakeLLMClient raises LLMInvalidOutputError
        (
            _two_responses(LLMInvalidOutputError("not valid json")),
            "bad_json",
        ),
        # extra field in item → Pydantic extra="forbid" → LLMInvalidOutputError
        (
            _two_responses(
                {
                    "items": [
                        {"module_id": 3, "position": None, "skip": True, "reason": "ok", "extra_field": "bad"},
                        _item(1, 1, False, "ok"),
                        _item(2, 2, False, "ok"),
                    ]
                }
            ),
            "extra_field",
        ),
        # unknown module_id
        (
            _two_responses(
                {
                    "items": [
                        _item(99, 1, False, "unknown module"),
                        _item(1, 2, False, "ok"),
                        _item(2, 3, False, "ok"),
                    ]
                }
            ),
            "unknown_module_id",
        ),
        # duplicate module_id (only 2 items, module 1 appears twice)
        (
            _two_responses(
                {
                    "items": [
                        _item(1, 1, False, "first"),
                        _item(1, 2, False, "duplicate"),
                    ]
                }
            ),
            "duplicate_id",
        ),
        # missing module (only 2 out of 3)
        (
            _two_responses(
                {
                    "items": [
                        _item(1, 1, False, "ok"),
                        _item(2, 2, False, "ok"),
                    ]
                }
            ),
            "missing_module",
        ),
        # position gap: modules 1,2 placed at 1 and 3 (gap at 2), module 3 skipped
        (
            _two_responses(
                {
                    "items": [
                        _item(3, None, True, "SQL score high"),
                        _item(1, 1, False, "ok"),
                        _item(2, 3, False, "gap here"),
                    ]
                }
            ),
            "position_gap",
        ),
        # duplicate position: modules 1 and 2 both at position 1
        (
            _two_responses(
                {
                    "items": [
                        _item(3, None, True, "SQL score high"),
                        _item(1, 1, False, "ok"),
                        _item(2, 1, False, "same position"),
                    ]
                }
            ),
            "duplicate_position",
        ),
        # skipped item with a position (module 3 skip=True, position=1)
        (
            _two_responses(
                {
                    "items": [
                        _item(3, 1, True, "SQL, skip but has position"),
                        _item(1, 2, False, "ok"),
                        _item(2, 3, False, "ok"),
                    ]
                }
            ),
            "skipped_has_position",
        ),
        # non-skipped item without position (module 1 skip=False, position=None)
        (
            _two_responses(
                {
                    "items": [
                        _item(3, None, True, "SQL score high"),
                        _item(1, None, False, "placed but no position"),
                        _item(2, 2, False, "ok"),
                    ]
                }
            ),
            "placed_no_position",
        ),
        # empty reason
        (
            _two_responses(
                {
                    "items": [
                        _item(3, None, True, ""),  # empty reason
                        _item(1, 1, False, "ok"),
                        _item(2, 2, False, "ok"),
                    ]
                }
            ),
            "empty_reason",
        ),
        # oversized reason (>300 chars)
        (
            _two_responses(
                {
                    "items": [
                        _item(3, None, True, "x" * 301),
                        _item(1, 1, False, "ok"),
                        _item(2, 2, False, "ok"),
                    ]
                }
            ),
            "oversized_reason",
        ),
    ],
    ids=lambda x: x if isinstance(x, str) else "",
)
def test_invalid_output_leads_to_fallback_after_retry(responses, desc):
    client = FakeLLMClient(responses=responses)
    result = generate_learning_path(
        client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
    )
    assert result.fallback_used is True, f"[{desc}] expected fallback_used=True"
    assert len(client.calls) == 2, f"[{desc}] expected 2 calls (original + 1 retry), got {len(client.calls)}"
    # Fallback must cover all 3 modules
    assert len(result.items) == 3, f"[{desc}] fallback should have 3 items"
    assert all(not i.is_skipped for i in result.items), f"[{desc}] fallback items must not be skipped"


def test_all_modules_skipped_leads_to_fallback():
    # All scores >= threshold so the skip-threshold check doesn't fire first;
    # the "at least one placed" check fires instead.
    all_skip = {
        "items": [
            _item(1, None, True, "High python score, skip"),
            _item(2, None, True, "High python OOP score, skip"),
            _item(3, None, True, "High sql score, skip"),
        ]
    }
    client = FakeLLMClient(responses=_two(all_skip))
    result = generate_learning_path(
        client,
        skill_scores={"python": 90, "sql": 90},
        modules=_MODULES,
        skip_threshold=_THRESHOLD,
    )
    assert result.fallback_used is True
    assert len(client.calls) == 2


# ---------------------------------------------------------------------------
# Test 8: provider error, not configured, breaker open → fallback; zero calls
# ---------------------------------------------------------------------------

class TestFallbackTriggers:
    def test_provider_error_saves_fallback(self):
        client = FakeLLMClient(responses=[LLMProviderError("server error")])
        result = generate_learning_path(
            client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
        )
        assert result.fallback_used is True
        # Provider error: no retry, so exactly 1 call
        assert len(client.calls) == 1

    def test_not_configured_saves_fallback_zero_calls(self):
        client = FakeLLMClient(not_configured=True)
        result = generate_learning_path(
            client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
        )
        assert result.fallback_used is True
        assert len(client.calls) == 0  # is_configured check fires before any call

    def test_breaker_open_saves_fallback_zero_calls(self):
        breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=9999)
        breaker.record_provider_failure()  # 1 failure = threshold → open
        client = FakeLLMClient()
        result = generate_learning_path(
            client,
            skill_scores=_SKILL_SCORES,
            modules=_MODULES,
            skip_threshold=_THRESHOLD,
            circuit_breaker=breaker,
        )
        assert result.fallback_used is True
        assert len(client.calls) == 0  # breaker check fires before any call

    def test_fallback_items_match_expected_ordering(self):
        # Verify the fallback items for each trigger have the right content
        client = FakeLLMClient(not_configured=True)
        result = generate_learning_path(
            client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
        )
        assert result.fallback_used is True
        module_ids = [i.module_id for i in result.items]
        assert module_ids == [1, 2, 3]  # ordered by order_index

    def test_llm_model_and_latency_null_when_no_call_made(self):
        client = FakeLLMClient(not_configured=True)
        result = generate_learning_path(
            client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
        )
        assert result.llm_model is None
        assert result.latency_ms is None
        assert result.raw_response is None

    def test_llm_model_set_when_call_was_made(self):
        # Provider error means a call WAS attempted → llm_model/latency should be set
        client = FakeLLMClient(responses=[LLMProviderError("err")])
        result = generate_learning_path(
            client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
        )
        assert result.fallback_used is True
        assert result.llm_model == "fake-gemini-model"
        assert result.latency_ms is not None


# ---------------------------------------------------------------------------
# Test 9: fallback path ordering (archived modules never appear)
# ---------------------------------------------------------------------------

class TestFallbackOrdering:
    def test_fallback_ordered_by_order_index(self):
        mods = [
            ModuleInfo(id=3, title="M3", description=None, difficulty="beginner",
                       skill_tag="sql", duration_minutes=None, order_index=10),
            ModuleInfo(id=1, title="M1", description=None, difficulty="beginner",
                       skill_tag="python", duration_minutes=None, order_index=1),
            ModuleInfo(id=2, title="M2", description=None, difficulty="intermediate",
                       skill_tag="python", duration_minutes=None, order_index=5),
        ]
        items = _build_fallback_path(mods)
        assert [i.module_id for i in items] == [1, 2, 3]

    def test_fallback_positions_are_1_based_contiguous(self):
        items = _build_fallback_path(_MODULES)
        positions = [i.position for i in items]
        assert positions == list(range(1, len(_MODULES) + 1))

    def test_fallback_nothing_skipped(self):
        items = _build_fallback_path(_MODULES)
        assert all(not i.is_skipped for i in items)

    def test_fallback_reasons_null(self):
        items = _build_fallback_path(_MODULES)
        assert all(i.reason is None for i in items)

    def test_archived_modules_absent_from_fallback(self):
        # The service layer filters archived modules before passing to generate_learning_path.
        # _build_fallback_path itself just orders what it receives; this test confirms
        # that if only non-archived modules are passed, only they appear.
        non_archived = [_MOD1, _MOD2]  # _MOD3 simulates "archived" by omission
        items = _build_fallback_path(non_archived)
        module_ids = {i.module_id for i in items}
        assert 3 not in module_ids
        assert module_ids == {1, 2}

    def test_fallback_via_generate_learning_path_respects_order(self):
        # With modules in reverse order_index order, the fallback should sort correctly
        reversed_mods = [_MOD3, _MOD2, _MOD1]  # order_index: 3, 2, 1
        client = FakeLLMClient(not_configured=True)
        result = generate_learning_path(
            client, skill_scores={}, modules=reversed_mods, skip_threshold=_THRESHOLD
        )
        assert result.fallback_used is True
        assert [i.module_id for i in result.items] == [1, 2, 3]  # sorted by order_index


# ---------------------------------------------------------------------------
# Test 19 (partial): log line contains operation=learning_path; no secrets
# ---------------------------------------------------------------------------

class TestLogging:
    def test_success_log_has_operation_learning_path(self, caplog):
        client = FakeLLMClient(responses=[_VALID_RESPONSE])
        with caplog.at_level(logging.INFO, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
            )
        messages = [r.getMessage() for r in caplog.records]
        assert any("operation=learning_path" in m for m in messages)

    def test_fallback_log_has_operation_learning_path(self, caplog):
        client = FakeLLMClient(responses=_two(LLMInvalidOutputError("bad output")))
        with caplog.at_level(logging.WARNING, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
            )
        messages = [r.getMessage() for r in caplog.records]
        assert any("operation=learning_path" in m for m in messages)

    def test_circuit_open_log_has_operation_learning_path(self, caplog):
        breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=9999)
        breaker.record_provider_failure()
        client = FakeLLMClient()
        with caplog.at_level(logging.WARNING, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES,
                skip_threshold=_THRESHOLD, circuit_breaker=breaker,
            )
        messages = [r.getMessage() for r in caplog.records]
        assert any("operation=learning_path" in m for m in messages)

    def test_not_configured_log_has_operation_learning_path(self, caplog):
        client = FakeLLMClient(not_configured=True)
        with caplog.at_level(logging.WARNING, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
            )
        messages = [r.getMessage() for r in caplog.records]
        assert any("operation=learning_path" in m for m in messages)

    def test_no_api_key_in_logs(self, caplog):
        client = FakeLLMClient(responses=[_VALID_RESPONSE])
        with caplog.at_level(logging.DEBUG, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
            )
        combined = " ".join(r.getMessage() for r in caplog.records)
        assert "api_key" not in combined.lower()
        assert "LLM_API_KEY" not in combined

    def test_no_prompt_text_in_logs(self, caplog):
        client = FakeLLMClient(responses=[_VALID_RESPONSE])
        with caplog.at_level(logging.DEBUG, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
            )
        combined = " ".join(r.getMessage() for r in caplog.records)
        # The module title "Python Basics" and score value should not appear in log messages
        assert "Python Basics" not in combined
        assert "Introduction to SQL" not in combined

    def test_log_contains_outcome_success(self, caplog):
        client = FakeLLMClient(responses=[_VALID_RESPONSE])
        with caplog.at_level(logging.INFO, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
            )
        messages = [r.getMessage() for r in caplog.records]
        assert any("outcome=success" in m for m in messages)

    def test_log_contains_outcome_invalid_output(self, caplog):
        client = FakeLLMClient(responses=_two(LLMInvalidOutputError("bad")))
        with caplog.at_level(logging.WARNING, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
            )
        messages = [r.getMessage() for r in caplog.records]
        assert any("outcome=invalid_output" in m for m in messages)

    def test_log_contains_provider_model_latency_attempts(self, caplog):
        client = FakeLLMClient(responses=[_VALID_RESPONSE])
        with caplog.at_level(logging.INFO, logger="backend.llm.generators"):
            generate_learning_path(
                client, skill_scores=_SKILL_SCORES, modules=_MODULES, skip_threshold=_THRESHOLD
            )
        messages = [r.getMessage() for r in caplog.records]
        success_msg = next(m for m in messages if "outcome=success" in m)
        assert "provider=" in success_msg
        assert "model=" in success_msg
        assert "latency_ms=" in success_msg
        assert "attempts=" in success_msg


# ---------------------------------------------------------------------------
# Additional validation unit tests (direct _validate_path_output calls)
# ---------------------------------------------------------------------------

class TestValidatePathOutput:
    def _ids(self):
        return {m.id for m in _MODULES}

    def _skill_map(self):
        return {m.id: m.skill_tag for m in _MODULES}

    def _validate(self, items: list[dict], skill_scores=None):
        return _validate_path_output(
            LLMPathOutput(items=[LLMPathItemOutput(**i) for i in items]),
            module_ids=self._ids(),
            skill_scores=skill_scores or _SKILL_SCORES,
            module_skill_map=self._skill_map(),
            skip_threshold=_THRESHOLD,
        )

    def test_valid_all_placed(self):
        items = self._validate([
            _item(1, 1, False, "First"),
            _item(2, 2, False, "Second"),
            _item(3, 3, False, "Third"),
        ])
        assert len(items) == 3
        assert all(not i.is_skipped for i in items)

    def test_valid_one_skipped(self):
        items = self._validate([
            _item(3, None, True, "SQL score above threshold"),
            _item(1, 1, False, "Start here"),
            _item(2, 2, False, "Then here"),
        ])
        placed = [i for i in items if not i.is_skipped]
        skipped = [i for i in items if i.is_skipped]
        assert len(placed) == 2
        assert len(skipped) == 1

    def test_reason_trimmed(self):
        items = self._validate([
            _item(3, None, True, "  SQL skip  "),
            _item(1, 1, False, " Python basics "),
            _item(2, 2, False, " Python OOP "),
        ])
        for item in items:
            if item.reason is not None:
                assert item.reason == item.reason.strip()

    def test_reason_exactly_300_chars_accepted(self):
        reason = "a" * 300
        items = self._validate([
            _item(3, None, True, reason),
            _item(1, 1, False, "ok"),
            _item(2, 2, False, "ok"),
        ])
        assert any(i.module_id == 3 for i in items)

    def test_reason_301_chars_rejected(self):
        with pytest.raises(LLMInvalidOutputError):
            self._validate([
                _item(3, None, True, "b" * 301),
                _item(1, 1, False, "ok"),
                _item(2, 2, False, "ok"),
            ])

    def test_whitespace_only_reason_rejected(self):
        with pytest.raises(LLMInvalidOutputError):
            self._validate([
                _item(3, None, True, "   "),
                _item(1, 1, False, "ok"),
                _item(2, 2, False, "ok"),
            ])

    def test_happy_path_result_has_correct_fields(self):
        items = self._validate([
            _item(3, None, True, "SQL score high"),
            _item(1, 1, False, "Start here"),
            _item(2, 2, False, "Then here"),
        ])
        m1 = next(i for i in items if i.module_id == 1)
        m3 = next(i for i in items if i.module_id == 3)
        assert m1.position == 1
        assert not m1.is_skipped
        assert m3.position is None
        assert m3.is_skipped
