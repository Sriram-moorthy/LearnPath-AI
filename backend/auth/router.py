"""Auth routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response, status
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy.orm import Session

from backend.auth.dependencies import CurrentUser, get_current_user
from backend.auth.schemas import (
    AcceptInviteRequest,
    DetailResponse,
    InvitationInfoRequest,
    InvitationInfoResponse,
    LoginRequest,
    MeResponse,
    RegisterOrganizationRequest,
    TokenResponse,
)
from backend.auth.service import AuthError, AuthService
from backend.core.config import get_settings
from backend.db import get_db_session
from backend.models.user import User

limiter = Limiter(key_func=get_remote_address)
router = APIRouter(prefix="/auth", tags=["auth"])


def _login_rate_limit() -> str:
    return get_settings().login_rate_limit


def _set_refresh_cookie(response: Response, token: str, max_age: int) -> None:
    settings = get_settings()
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        path=settings.refresh_cookie_path,
        domain=settings.cookie_domain,
        max_age=max_age,
    )


def _clear_refresh_cookie(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path=settings.refresh_cookie_path,
        domain=settings.cookie_domain,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        httponly=True,
    )


def _error_response(exc: AuthError):
    from fastapi.responses import JSONResponse

    resp = JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("/register-organization", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register_organization(
    payload: RegisterOrganizationRequest,
    response: Response,
    db: Session = Depends(get_db_session),
):
    service = AuthService(db)
    try:
        result = service.register_organization(
            organization_name=payload.organization_name,
            user_name=payload.user_name,
            email=str(payload.email),
            password=payload.password,
        )
    except AuthError as exc:
        return _error_response(exc)

    _set_refresh_cookie(response, result["refresh_token"], result["refresh_max_age"])
    response.headers["Cache-Control"] = "no-store"
    return result["response"]


@router.post("/login", response_model=TokenResponse)
@limiter.limit(_login_rate_limit)
def login(
    request: Request,
    payload: LoginRequest,
    response: Response,
    db: Session = Depends(get_db_session),
):
    service = AuthService(db)
    try:
        result = service.login(email=str(payload.email), password=payload.password)
    except AuthError as exc:
        return _error_response(exc)

    _set_refresh_cookie(response, result["refresh_token"], result["refresh_max_age"])
    response.headers["Cache-Control"] = "no-store"
    return result["response"]


@router.post("/refresh", response_model=TokenResponse)
def refresh(request: Request, response: Response, db: Session = Depends(get_db_session)):
    settings = get_settings()
    raw = request.cookies.get(settings.refresh_cookie_name)
    service = AuthService(db)
    try:
        result = service.refresh(raw_refresh_token=raw)
    except AuthError as exc:
        resp = _error_response(exc)
        _clear_refresh_cookie(resp)
        return resp

    _set_refresh_cookie(response, result["refresh_token"], result["refresh_max_age"])
    response.headers["Cache-Control"] = "no-store"
    return result["response"]


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, db: Session = Depends(get_db_session)):
    settings = get_settings()
    raw = request.cookies.get(settings.refresh_cookie_name)
    service = AuthService(db)
    service.logout(raw_refresh_token=raw)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/me", response_model=MeResponse)
def me(
    response: Response,
    current_user: CurrentUser = Depends(get_current_user),
    db: Session = Depends(get_db_session),
):
    user = db.get(User, current_user.id)
    if user is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=401, detail="Invalid token", headers={"WWW-Authenticate": "Bearer"})
    response.headers["Cache-Control"] = "no-store"
    return {
        "id": user.id,
        "user_name": user.user_name,
        "email": user.email,
        "role": user.role,
        "organization_id": user.organization_id,
    }


@router.post("/invitation-info", response_model=InvitationInfoResponse)
def invitation_info(payload: InvitationInfoRequest, response: Response, db: Session = Depends(get_db_session)):
    service = AuthService(db)
    try:
        result = service.invitation_info(token=payload.token)
    except AuthError as exc:
        return _error_response(exc)
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/accept-invite", response_model=DetailResponse, status_code=status.HTTP_201_CREATED)
def accept_invite(payload: AcceptInviteRequest, response: Response, db: Session = Depends(get_db_session)):
    service = AuthService(db)
    try:
        result = service.accept_invite(token=payload.token, password=payload.password)
    except AuthError as exc:
        return _error_response(exc)
    response.headers["Cache-Control"] = "no-store"
    return result
