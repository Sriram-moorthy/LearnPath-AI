"""FastAPI application."""

from __future__ import annotations

import logging
import time

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from backend.assessments.router import router as assessments_router
from backend.auth.router import limiter as auth_limiter
from backend.auth.router import router as auth_router
from backend.core.config import get_settings
from backend.courses.router import router as courses_router
from backend.invitations.router import router as invitations_router
from backend.learner.router import router as learner_router
from backend.llm.circuit_breaker import CircuitBreaker
from backend.llm.client import LLMClient
from backend.llm.fake_client import FakeLLMClient
from backend.llm.gemini_client import GeminiClient
from backend.services.email_sender import EmailSender, SMTPEmailSender

logger = logging.getLogger(__name__)


def create_app(
    email_sender: EmailSender | None = None,
    llm_client: LLMClient | None = None,
) -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="LearnPath AI")

    app.state.limiter = auth_limiter

    def _rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
        headers: dict[str, str] = {}
        try:
            limit_info = getattr(request.state, "view_rate_limit", None)
            if limit_info is not None:
                rate_limit_item, identifiers = limit_info
                lim = request.app.state.limiter
                window_stats = lim.limiter.get_window_stats(rate_limit_item, *identifiers)
                reset_in = 1 + window_stats[0]
                headers["Retry-After"] = str(max(1, int(reset_in - time.time())))
        except Exception:
            pass
        return JSONResponse(
            status_code=429,
            content={"detail": "Rate limit exceeded. Please try again later."},
            headers=headers,
        )

    app.add_exception_handler(RateLimitExceeded, _rate_limit_handler)
    app.state.email_sender = email_sender or SMTPEmailSender()
    if llm_client is not None:
        app.state.llm_client = llm_client
    elif settings.llm_provider == "fake":
        app.state.llm_client = FakeLLMClient()
    else:
        breaker = CircuitBreaker(
            failure_threshold=settings.circuit_breaker_failure_threshold,
            cooldown_seconds=settings.circuit_breaker_cooldown_seconds,
        )
        app.state.llm_client = GeminiClient(circuit_breaker=breaker)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error")
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    app.include_router(auth_router)
    app.include_router(invitations_router)
    app.include_router(courses_router)
    app.include_router(assessments_router)
    app.include_router(learner_router)
    return app


app = create_app()
