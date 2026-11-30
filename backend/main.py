"""FastAPI application."""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from backend.auth.router import limiter as auth_limiter
from backend.auth.router import router as auth_router
from backend.core.config import get_settings
from backend.courses.router import router as courses_router
from backend.invitations.router import router as invitations_router
from backend.services.email_sender import EmailSender, SMTPEmailSender

logger = logging.getLogger(__name__)


def create_app(email_sender: EmailSender | None = None) -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="LearnPath AI")

    app.state.limiter = auth_limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.state.email_sender = email_sender or SMTPEmailSender()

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
    return app


app = create_app()
