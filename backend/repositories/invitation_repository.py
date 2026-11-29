"""Invitation repository."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from backend.models.invitation import Invitation


class InvitationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(self, invitation_id: int) -> Invitation | None:
        return self.db.get(Invitation, invitation_id)

    def get_by_hash_for_update(self, token_hash: str) -> Invitation | None:
        stmt = select(Invitation).where(Invitation.token_hash == token_hash).with_for_update()
        return self.db.execute(stmt).scalar_one_or_none()

    def get_by_hash(self, token_hash: str) -> Invitation | None:
        stmt = select(Invitation).where(Invitation.token_hash == token_hash)
        return self.db.execute(stmt).scalar_one_or_none()

    def revoke_pending_by_email(self, email: str, when: datetime | None = None) -> int:
        revoked_at = when or datetime.now(timezone.utc)
        normalized = email.strip().lower()
        stmt = (
            update(Invitation)
            .where(
                func.lower(Invitation.email) == normalized,
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        result = self.db.execute(stmt)
        self.db.flush()
        return result.rowcount or 0

    def create(
        self,
        *,
        organization_id: int,
        invited_by: int,
        user_name: str,
        email: str,
        role: str,
        job_title: str | None,
        token_hash: str,
        expires_at: datetime,
    ) -> Invitation:
        invitation = Invitation(
            organization_id=organization_id,
            invited_by=invited_by,
            user_name=user_name,
            email=email.strip().lower(),
            role=role,
            job_title=job_title,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        self.db.add(invitation)
        self.db.flush()
        return invitation

    def list_for_org(
        self,
        *,
        organization_id: int,
        page: int,
        page_size: int,
        status: str | None,
    ) -> tuple[list[Invitation], int]:
        now = datetime.now(timezone.utc)
        stmt = select(Invitation).where(Invitation.organization_id == organization_id)
        count_stmt = select(func.count()).select_from(Invitation).where(
            Invitation.organization_id == organization_id
        )

        if status == "used":
            cond = Invitation.used_at.is_not(None)
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)
        elif status == "revoked":
            cond = Invitation.revoked_at.is_not(None)
            stmt = stmt.where(cond)
            count_stmt = count_stmt.where(cond)
        elif status == "expired":
            cond = (
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at <= now,
            )
            stmt = stmt.where(*cond)
            count_stmt = count_stmt.where(*cond)
        elif status == "pending":
            cond = (
                Invitation.used_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now,
            )
            stmt = stmt.where(*cond)
            count_stmt = count_stmt.where(*cond)

        total = self.db.execute(count_stmt).scalar_one()
        stmt = stmt.order_by(Invitation.id.desc()).offset((page - 1) * page_size).limit(page_size)
        items = list(self.db.execute(stmt).scalars().all())
        return items, total
