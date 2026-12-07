"""Fake LLM client for deterministic testing."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from backend.llm.circuit_breaker import CircuitBreaker
from backend.llm.client import (
    LLMClient,
    LLMError,
    LLMInvalidOutputError,
    LLMNotConfiguredError,
)

T = TypeVar("T", bound=BaseModel)


class FakeLLMClient(LLMClient):
    """Scriptable LLM client for tests. Never calls an external provider."""

    provider_name = "fake"

    def __init__(
        self,
        responses: list[Any] | None = None,
        *,
        model: str = "fake-gemini-model",
        not_configured: bool = False,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self._responses: deque[Any] = deque(responses or [])
        self._model = model
        self.not_configured = not_configured
        self.circuit_breaker = circuit_breaker
        self.calls: list[dict[str, Any]] = []

    @property
    def model_name(self) -> str | None:
        return self._model

    @property
    def is_configured(self) -> bool:
        return not self.not_configured

    def queue_response(self, response: Any) -> None:
        self._responses.append(response)

    def set_responses(self, responses: list[Any]) -> None:
        self._responses = deque(responses)

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "response_model": response_model,
            }
        )

        if self.not_configured:
            raise LLMNotConfiguredError("AI generation is not configured")

        if not self._responses:
            raise LLMInvalidOutputError("FakeLLMClient has no scripted responses left")

        item = self._responses.popleft()
        if callable(item):
            item = item(system_prompt, user_prompt, response_model)

        if isinstance(item, LLMError):
            raise item
        if isinstance(item, Exception):
            raise item

        try:
            if isinstance(item, str):
                return response_model.model_validate_json(item)
            if isinstance(item, response_model):
                return item
            return response_model.model_validate(item)
        except (ValidationError, ValueError) as exc:
            raise LLMInvalidOutputError("FakeLLMClient output failed schema validation") from exc
