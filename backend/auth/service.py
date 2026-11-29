"""Authentication service."""

from __future__ import annotations

import re
import secrets
import string
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.auth.security import (
    create_access_token,
    dummy_verify_password,
    generate_invitation_token,
    generate_refresh_token,
    hash_password,
    hash_token,
    verify_password,
)
from backend.core.config import get_settings
from backend.models.invitation import Invitation
from backend.models.refresh_token import RefreshToken
from backend.models.user import User
from backend.repositories.invitation_repository import InvitationRepository
from backend.repositories.learner_profile_repository import LearnerProfileRepository
from backend.repositories.organization_repository import OrganizationRepository
from backend.repositories.refresh_token_repository import RefreshTokenRepository
from backend.repositories.user_repository import UserRepository


class AuthError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class AuthResult:
    access_token: str
    expires_in: int
    user: User
    refresh_token: str
    refresh_max_age: int


@dataclass(frozen=True)
class RefreshResult:
    access_token: str
    expires_in: int
    user: User
    refresh_token: str
    refresh_max_age: int


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_email(email: str) -> str:
    return email.strip().lower()


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    slug = slug[:200].strip("-")
    return slug or "org"


def _random_slug_suffix() -> str:
    alphabet = string.ascii_lowercase + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(4))


def _validate_password(password: str) -> None:
    settings = get_settings()
    if len(password) < settings.password_min_length or len(password) > 128:
        raise AuthError(422, f"Password must be between {settings.password_min_length} and 128 characters")


def _token_response_payload(user: User, access_token: str, expires_in: int) -> dict:
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": {
            "id": user.id,
            "user_name": user.user_name,
            "email": user.email,
            "role": user.role,
            "organization_id": user.organization_id,
        },
    }


class AuthService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.settings = get_settings()
        self.org_repo = OrganizationRepository(db)
        self.user_repo = UserRepository(db)
        self.profile_repo = LearnerProfileRepository(db)
        self.refresh_repo = RefreshTokenRepository(db)
        self.invitation_repo = InvitationRepository(db)

    def _create_refresh_token(self, user_id: int) -> tuple[str, RefreshToken]:
        raw = generate_refresh_token()
        expires_at = _utcnow() + timedelta(days=self.settings.refresh_token_ttl_days)
        row = self.refresh_repo.create(user_id=user_id, token_hash=hash_token(raw), expires_at=expires_at)
        max_age = self.settings.refresh_token_ttl_days * 86400
        return raw, row, max_age

    def _issue_auth_result(self, user: User) -> AuthResult:
        access_token = create_access_token(user.id, user.organization_id, user.role)
        raw_refresh, _row, max_age = self._create_refresh_token(user.id)
        return AuthResult(
            access_token=access_token,
            expires_in=self.settings.access_token_ttl_minutes * 60,
            user=user,
            refresh_token=raw_refresh,
            refresh_max_age=max_age,
        )

    def register_organization(self, *, organization_name: str, user_name: str, email: str, password: str) -> dict:
        _validate_password(password)
        normalized_email = _normalize_email(email)
        existing = self.user_repo.get_by_email(normalized_email)
        if existing is not None:
            raise AuthError(409, "Email already registered")

        base_slug = _slugify(organization_name)
        try:
            for attempt in range(6):
                slug = base_slug if attempt == 0 else f"{base_slug[:200]}-{_random_slug_suffix()}"
                slug = slug[:255]
                try:
                    with self.db.begin_nested():
                        org = self.org_repo.create(organization_name, slug)
                        user = self.user_repo.create(
                            organization_id=org.id,
                            user_name=user_name,
                            email=normalized_email,
                            password_hash=hash_password(password),
                            role="admin",
                            is_active=True,
                            last_login_at=_utcnow(),
                        )
                    self.db.flush()
                    break
                except IntegrityError as exc:
                    # If email conflict, no org row should remain.
                    existing_after = self.user_repo.get_by_email(normalized_email)
                    if existing_after is not None:
                        raise AuthError(409, "Email already registered") from exc
                    # slug collision: retry
                    if self.org_repo.get_by_slug(slug) is not None and attempt < 5:
                        continue
                    raise
            else:
                raise AuthError(409, "Could not generate a unique organization slug")

            result = self._issue_auth_result(user)
            self.db.commit()
            return {
                "response": _token_response_payload(user, result.access_token, result.expires_in),
                "refresh_token": result.refresh_token,
                "refresh_max_age": result.refresh_max_age,
            }
        except AuthError:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

    def login(self, *, email: str, password: str) -> dict:
        normalized_email = _normalize_email(email)
        try:
            user = self.user_repo.get_by_email(normalized_email)
            if user is None:
                dummy_verify_password(password)
                raise AuthError(401, "Invalid email or password")
            if not verify_password(user.password_hash, password) or not user.is_active:
                raise AuthError(401, "Invalid email or password")

            self.user_repo.set_last_login(user, _utcnow())
            result = self._issue_auth_result(user)
            self.db.commit()
            return {
                "response": _token_response_payload(user, result.access_token, result.expires_in),
                "refresh_token": result.refresh_token,
                "refresh_max_age": result.refresh_max_age,
            }
        except AuthError:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

    def refresh(self, *, raw_refresh_token: str | None) -> dict:
        if not raw_refresh_token:
            raise AuthError(401, "Invalid refresh token")

        token_hash = hash_token(raw_refresh_token)
        committed = False
        try:
            token_row = self.refresh_repo.get_by_hash_for_update(token_hash)
            if token_row is None:
                raise AuthError(401, "Invalid refresh token")

            if token_row.revoked_at is not None:
                self.refresh_repo.revoke_all_for_user(token_row.user_id, _utcnow())
                self.db.commit()
                committed = True
                raise AuthError(401, "Invalid refresh token")

            if token_row.expires_at <= _utcnow():
                raise AuthError(401, "Invalid refresh token")

            user = self.user_repo.get_by_id(token_row.user_id)
            if user is None or not user.is_active:
                self.refresh_repo.revoke(token_row, _utcnow())
                self.db.commit()
                committed = True
                raise AuthError(401, "Invalid refresh token")

            new_raw = generate_refresh_token()
            new_row = self.refresh_repo.create(
                user_id=user.id,
                token_hash=hash_token(new_raw),
                expires_at=_utcnow() + timedelta(days=self.settings.refresh_token_ttl_days),
            )
            token_row.revoked_at = _utcnow()
            token_row.replaced_by_id = new_row.id
            self.db.flush()

            access_token = create_access_token(user.id, user.organization_id, user.role)
            self.db.commit()
            committed = True
            return {
                "response": _token_response_payload(user, access_token, self.settings.access_token_ttl_minutes * 60),
                "refresh_token": new_raw,
                "refresh_max_age": self.settings.refresh_token_ttl_days * 86400,
            }
        except AuthError:
            if not committed:
                self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

    def logout(self, *, raw_refresh_token: str | None) -> None:
        if not raw_refresh_token:
            return
        token_hash = hash_token(raw_refresh_token)
        try:
            token_row = self.refresh_repo.get_by_hash_for_update(token_hash)
            if token_row is not None and token_row.revoked_at is None:
                self.refresh_repo.revoke(token_row, _utcnow())
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def invitation_info(self, *, token: str) -> dict:
        token_hash = hash_token(token)
        try:
            invitation = self.invitation_repo.get_by_hash(token_hash)
            if self._invitation_invalid(invitation):
                raise AuthError(400, "Invalid or expired invitation")
            org = self.org_repo.get_by_id(invitation.organization_id)
            if org is None:
                raise AuthError(400, "Invalid or expired invitation")
            return {
                "user_name": invitation.user_name,
                "email": invitation.email,
                "organization_name": org.name,
            }
        except AuthError:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

    def accept_invite(self, *, token: str, password: str) -> dict:
        token_hash = hash_token(token)
        try:
            invitation = self.invitation_repo.get_by_hash_for_update(token_hash)
            if self._invitation_invalid(invitation):
                raise AuthError(400, "Invalid or expired invitation")

            _validate_password(password)

            existing_user = self.user_repo.get_by_email(invitation.email)
            if existing_user is not None:
                raise AuthError(400, "Invalid or expired invitation")

            user = self.user_repo.create(
                organization_id=invitation.organization_id,
                user_name=invitation.user_name,
                email=invitation.email,
                password_hash=hash_password(password),
                role=invitation.role,
                is_active=True,
            )
            self.profile_repo.create(user_id=user.id, job_title=invitation.job_title)
            invitation.used_at = _utcnow()
            self.db.flush()
            self.db.commit()
            return {"detail": "Account created. Please log in."}
        except AuthError:
            self.db.rollback()
            raise
        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _invitation_invalid(invitation: Invitation | None) -> bool:
        if invitation is None:
            return True
        now = _utcnow()
        if invitation.used_at is not None:
            return True
        if invitation.revoked_at is not None:
            return True
        if invitation.expires_at <= now:
            return True
        return False
