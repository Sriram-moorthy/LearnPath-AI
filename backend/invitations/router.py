"""Invitation routes (admin only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.auth.dependencies import CurrentUser, require_admin
from backend.db import get_db_session
from backend.invitations.schemas import (
    CreateInvitationRequest,
    InvitationListResponse,
    InvitationResponse,
)
from backend.invitations.service import InvitationError, InvitationService

router = APIRouter(prefix="/invitations", tags=["invitations"])


def _error_response(exc: InvitationError) -> JSONResponse:
    resp = JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.post("", response_model=InvitationResponse, status_code=status.HTTP_201_CREATED)
def create_invitation(
    payload: CreateInvitationRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = InvitationService(db, request.app.state.email_sender)
    try:
        result = service.create_invitation(
            current_user=current_user,
            user_name=payload.user_name,
            email=str(payload.email),
            job_title=payload.job_title,
        )
    except InvitationError as exc:
        return _error_response(exc)
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("", response_model=InvitationListResponse)
def list_invitations(
    request: Request,
    response: Response,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    status_filter: str | None = Query(default=None, alias="status"),
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = InvitationService(db, request.app.state.email_sender)
    result = service.list_invitations(
        organization_id=current_user.organization_id,
        page=page,
        page_size=page_size,
        status=status_filter,
    )
    response.headers["Cache-Control"] = "no-store"
    return result


@router.post("/{invitation_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_invitation(
    invitation_id: int,
    request: Request,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = InvitationService(db, request.app.state.email_sender)
    try:
        service.revoke_invitation(invitation_id=invitation_id, organization_id=current_user.organization_id)
    except InvitationError as exc:
        return _error_response(exc)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/{invitation_id}/resend", response_model=InvitationResponse, status_code=status.HTTP_201_CREATED)
def resend_invitation(
    invitation_id: int,
    request: Request,
    response: Response,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = InvitationService(db, request.app.state.email_sender)
    try:
        result = service.resend_invitation(invitation_id=invitation_id, organization_id=current_user.organization_id)
    except InvitationError as exc:
        return _error_response(exc)
    response.headers["Cache-Control"] = "no-store"
    return result
