"""Google Gemini LLM client using google-genai."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Any, TypeVar

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, ValidationError

from backend.core.config import get_settings
from backend.llm.circuit_breaker import CircuitBreaker
from backend.llm.client import (
    LLMClient,
    LLMInvalidOutputError,
    LLMNotConfiguredError,
    LLMProviderError,
)

T = TypeVar("T", bound=BaseModel)


def _extract_retry_after(exc: genai_errors.APIError) -> float | None:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if not headers:
        return None
    raw = None
    for k, v in headers.items():
        if str(k).lower() == "retry-after":
            raw = v
            break
    if raw is None:
        return None
    try:
        val = float(raw)
        return val if val >= 0 else None
    except (TypeError, ValueError):
        return None


def _is_retryable_status(status_code: Any) -> bool:
    return status_code == 429 or (isinstance(status_code, int) and 500 <= status_code < 600)


class GeminiClient(LLMClient):
    """Gemini implementation of LLMClient using the google-genai SDK."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        jitter: Callable[[float, float], float] = random.uniform,
        client_factory: Callable[..., Any] | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self._sleep = sleep
        self._clock = clock
        self._jitter = jitter
        self._client_factory = client_factory
        self.circuit_breaker = circuit_breaker

    @property
    def model_name(self) -> str | None:
        return get_settings().llm_model

    @property
    def is_configured(self) -> bool:
        settings = get_settings()
        return bool(settings.llm_api_key and settings.llm_model)

    @staticmethod
    def _default_client_factory(*, api_key: str, timeout_ms: int) -> Any:
        return genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=timeout_ms),
        )

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        settings = get_settings()
        if not settings.llm_api_key or not settings.llm_model:
            raise LLMNotConfiguredError("AI generation is not configured")

        timeout_ms = max(1, settings.llm_timeout_seconds) * 1000
        factory = self._client_factory or self._default_client_factory
        client = factory(api_key=settings.llm_api_key, timeout_ms=timeout_ms)

        start = self._clock()
        base = max(0.0, settings.llm_backoff_base_seconds)
        max_total = max(0.0, settings.llm_backoff_max_total_seconds)
        attempt_idx = 0

        while True:
            try:
                response = client.models.generate_content(
                    model=settings.llm_model,
                    contents=user_prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        response_mime_type="application/json",
                        response_schema=response_model,
                        temperature=0.2,
                    ),
                )
                break
            except genai_errors.APIError as exc:
                status_code = getattr(exc, "code", None)
                if not _is_retryable_status(status_code):
                    raise LLMProviderError(f"APIError status={status_code}") from None

                delay = base * (2**attempt_idx) + self._jitter(0.0, base)
                retry_after = _extract_retry_after(exc)
                if retry_after is not None:
                    delay = max(delay, retry_after)

                elapsed = self._clock() - start
                remaining = max_total - elapsed
                if remaining <= 0 or delay > remaining:
                    raise LLMProviderError(f"APIError status={status_code}") from None

                self._sleep(delay)
                attempt_idx += 1
            except TimeoutError:
                raise LLMProviderError("TimeoutError") from None
            except Exception as exc:
                raise LLMProviderError(f"{type(exc).__name__}") from None

        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise LLMInvalidOutputError("LLM returned an empty response")

        try:
            return response_model.model_validate_json(raw_text)
        except (ValidationError, ValueError):
            raise LLMInvalidOutputError("LLM output failed schema validation") from None
