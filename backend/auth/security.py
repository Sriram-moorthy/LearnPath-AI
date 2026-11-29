"""Security primitives. No database access in this module."""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHash, VerifyMismatchError

from backend.core.config import get_settings

_password_hasher = PasswordHasher()
DUMMY_PASSWORD_HASH = _password_hasher.hash("dummy-password-for-timing")


class InvalidTokenError(Exception):
    """Raised when a token cannot be decoded or is invalid."""


@dataclass(frozen=True)
class TokenPayload:
    user_id: int
    organization_id: int
    role: str


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHash):
        return False


def dummy_verify_password(password: str) -> None:
    verify_password(DUMMY_PASSWORD_HASH, password)


def create_access_token(user_id: int, organization_id: int, role: str) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "org": organization_id,
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_ttl_minutes),
        "iss": settings.jwt_issuer,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> TokenPayload:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "iss"]},
        )
    except Exception as exc:
        raise InvalidTokenError("Invalid token") from exc

    try:
        user_id = int(payload["sub"])
        organization_id = int(payload["org"])
        role = str(payload["role"])
    except Exception as exc:
        raise InvalidTokenError("Invalid token claims") from exc

    return TokenPayload(user_id=user_id, organization_id=organization_id, role=role)


def generate_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def generate_invitation_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
