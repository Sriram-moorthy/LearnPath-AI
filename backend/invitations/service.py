"""Invitation service."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from backend.auth.security import generate_invitation_token, hash_token
from backend.core.config import get_settings
from backend.models.invitation import Invitation
from backend.repositories.invitation_repository import InvitationRepository
from backend.repositories.organization_repository import OrganizationRepository
from backend.repositories.user_repository import UserRepository
from backend.services.email_sender import EmailMessageData, EmailSender


logger = logging.getLogger(__name__)


class InvitationError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def invitation_status(invitation: Invitation, now: datetime | None = None) -> str:
    now = now or _utcnow()
    if invitation.used_at is not None:
        return "used"
    if invitation.revoked_at is not None:
        return "revoked"
    if invitation.expires_at <= now:
        return "expired"
    return "pending"


def invitation_to_response(invitation: Invitation) -> dict:
    return {
        "id": invitation.id,
        "user_name": invitation.user_name,
        "email": invitation.email,
        "role": invitation.role,
        "job_title": invitation.job_title,
        "status": invitation_status(invitation),
        "expires_at": invitation.expires_at,
        "sent_at": invitation.sent_at,
        "created_at": invitation.created_at,
    }


class InvitationService:
    def __init__(self, db: Session, email_sender: EmailSender) -> None:
        self.db = db
        self.email_sender = email_sender
        self.settings = get_settings()
        self.invitation_repo = InvitationRepository(db)
        self.user_repo = UserRepository(db)
        self.org_repo = OrganizationRepository(db)

    def _build_email(self, *, org_name: str, raw_token: str, expires_at: datetime, to_email: str) -> EmailMessageData:
        link = f"{self.settings.frontend_url.rstrip('/')}/accept-invite?token={raw_token}"
        subject = f"You've been invited to {org_name} on LearnPath AI"
        body = (
            f"You have been invited to join {org_name} on LearnPath AI.\n\n"
            f"Set your password using this link:\n{link}\n\n"
            f"This invitation expires on {expires_at.isoformat()}.\n"
        )
        return EmailMessageData(to_email=to_email, subject=subject, body=body)

    def _send_invitation_email(self, invitation: Invitation, raw_token: str) -> None:
        org = self.org_repo.get_by_id(invitation.organization_id)
        org_name = org.name if org else "your organization"
        message = self._build_email(
            org_name=org_name,
            raw_token=raw_token,
            expires_at=invitation.expires_at,
            to_email=invitation.email,
        )
        try:
            self.email_sender.send(message)
        except Exception as exc:
            exc_class = type(exc).__name__
            # Log the exception class and message only — never the token, link, password, or body.
            logger.warning(
                "Invitation %d email send failed: %s: %s",
                invitation.id,
                exc_class,
                exc,
            )
            invitation.send_error = exc_class
            self.db.commit()
            raise InvitationError(502, "Invitation saved but the email could not be sent. Use resend.")
        invitation.sent_at = _utcnow()
        invitation.send_error = None
        self.db.commit()

    def create_invitation(self, *, current_user, user_name: str, email: str, job_title: str | None) -> dict:
        normalized_email = email.strip().lower()
        try:
            existing_user = self.user_repo.get_by_email(normalized_email)
            if existing_user is not None:
                raise InvitationError(409, "A user with this email already exists")

            self.invitation_repo.revoke_pending_by_email(normalized_email, _utcnow())
            raw_token = generate_invitation_token()
            invitation = self.invitation_repo.create(
                organization_id=current_user.organization_id,
                invited_by=current_user.id,
                user_name=user_name,
                email=normalized_email,
                role="learner",
                job_title=job_title,
                token_hash=hash_token(raw_token),
                expires_at=_utcnow() + timedelta(days=self.settings.invitation_ttl_days),
            )
            self.db.commit()
        except InvitationError:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

        self._send_invitation_email(invitation, raw_token)
        self.db.refresh(invitation)
        return invitation_to_response(invitation)

    def list_invitations(self, *, organization_id: int, page: int, page_size: int, status: str | None) -> dict:
        page = max(1, page)
        page_size = min(max(1, page_size), 100)
        items, total = self.invitation_repo.list_for_org(
            organization_id=organization_id, page=page, page_size=page_size, status=status
        )
        return {
            "items": [invitation_to_response(i) for i in items],
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def _get_org_invitation(self, invitation_id: int, organization_id: int) -> Invitation:
        invitation = self.invitation_repo.get_by_id(invitation_id)
        if invitation is None or invitation.organization_id != organization_id:
            raise InvitationError(404, "Invitation not found")
        return invitation

    def revoke_invitation(self, *, invitation_id: int, organization_id: int) -> None:
        try:
            invitation = self._get_org_invitation(invitation_id, organization_id)
            if invitation.used_at is not None or invitation.revoked_at is not None:
                raise InvitationError(409, "Invitation cannot be revoked")
            invitation.revoked_at = _utcnow()
            self.db.commit()
        except InvitationError:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

    def resend_invitation(self, *, invitation_id: int, organization_id: int) -> dict:
        try:
            invitation = self._get_org_invitation(invitation_id, organization_id)
            if invitation.used_at is not None:
                raise InvitationError(409, "Invitation cannot be resent")

            raw_token = generate_invitation_token()
            if invitation.used_at is None and invitation.revoked_at is None:
                invitation.revoked_at = _utcnow()

            new_invitation = self.invitation_repo.create(
                organization_id=invitation.organization_id,
                invited_by=invitation.invited_by,
                user_name=invitation.user_name,
                email=invitation.email,
                role=invitation.role,
                job_title=invitation.job_title,
                token_hash=hash_token(raw_token),
                expires_at=_utcnow() + timedelta(days=self.settings.invitation_ttl_days),
            )
            self.db.commit()
        except InvitationError:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

        self._send_invitation_email(new_invitation, raw_token)
        self.db.refresh(new_invitation)
        return invitation_to_response(new_invitation)
