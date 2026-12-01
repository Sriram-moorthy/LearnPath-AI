"""In-memory, thread-safe circuit breaker for LLM provider calls."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from backend.llm.client import LLMUnavailableError


class CircuitBreaker:
    """Opens after N consecutive provider failures and allows one trial after cooldown."""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        cooldown_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._failure_threshold = max(1, failure_threshold)
        self._cooldown_seconds = max(0.0, cooldown_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._state = "closed"
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def state(self) -> str:
        with self._lock:
            return self._state

    @property
    def consecutive_failures(self) -> int:
        with self._lock:
            return self._consecutive_failures

    def before_call(self) -> None:
        with self._lock:
            if self._state == "closed":
                return
            if self._state == "open":
                assert self._opened_at is not None
                if self._clock() - self._opened_at >= self._cooldown_seconds:
                    self._state = "half_open"
                    self._trial_in_flight = True
                    return
                raise LLMUnavailableError("AI service is temporarily unavailable")
            if self._state == "half_open":
                if self._trial_in_flight:
                    raise LLMUnavailableError("AI service is temporarily unavailable")
                self._trial_in_flight = True

    def record_success(self) -> None:
        with self._lock:
            self._state = "closed"
            self._consecutive_failures = 0
            self._opened_at = None
            self._trial_in_flight = False

    def record_provider_failure(self) -> None:
        with self._lock:
            self._trial_in_flight = False
            if self._state == "half_open":
                self._state = "open"
                self._opened_at = self._clock()
                self._consecutive_failures = self._failure_threshold
                return

            self._consecutive_failures += 1
            if self._consecutive_failures >= self._failure_threshold:
                self._state = "open"
                self._opened_at = self._clock()

    def record_invalid_output(self) -> None:
        """Invalid output does not count as a provider failure."""
        with self._lock:
            self._trial_in_flight = False
            if self._state == "half_open":
                self._state = "closed"
                self._consecutive_failures = 0
                self._opened_at = None
