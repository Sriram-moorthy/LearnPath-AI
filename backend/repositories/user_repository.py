"""User repository."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.user import User


class UserRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(self, user_id: int) -> User | None:
        return self.db.get(User, user_id)

    def get_by_email(self, email: str) -> User | None:
        normalized = email.strip().lower()
        stmt = select(User).where(func.lower(User.email) == normalized)
        return self.db.execute(stmt).scalar_one_or_none()

    def create(
        self,
        *,
        organization_id: int,
        user_name: str,
        email: str,
        password_hash: str,
        role: str,
        is_active: bool = True,
        last_login_at: datetime | None = None,
    ) -> User:
        user = User(
            organization_id=organization_id,
            user_name=user_name,
            email=email.strip().lower(),
            password_hash=password_hash,
            role=role,
            is_active=is_active,
            last_login_at=last_login_at,
        )
        self.db.add(user)
        self.db.flush()
        return user

    def set_last_login(self, user: User, when: datetime | None = None) -> None:
        user.last_login_at = when or datetime.now(timezone.utc)
        self.db.flush()
