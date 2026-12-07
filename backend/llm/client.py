"""LLM client interface and exception types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """Base exception for LLM client failures."""


class LLMNotConfiguredError(LLMError):
    """Raised when the LLM provider is not configured (e.g., missing API key or model)."""


class LLMProviderError(LLMError):
    """Raised on network, timeout, quota, or provider HTTP errors."""


class LLMInvalidOutputError(LLMError):
    """Raised when the LLM returns invalid JSON or output that fails validation."""


class LLMUnavailableError(LLMError):
    """Raised when the LLM circuit breaker is open."""


class LLMClient(ABC):
    """Provider-agnostic interface for structured JSON generation."""

    provider_name: str = "unknown"

    @property
    def model_name(self) -> str | None:
        return None

    @property
    def is_configured(self) -> bool:
        """Return False when the client lacks the credentials to make calls."""
        return True

    @abstractmethod
    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        """Generate structured JSON validated against response_model."""
        raise NotImplementedError
