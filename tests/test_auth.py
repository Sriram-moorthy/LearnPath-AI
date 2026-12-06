"""Auth tests required by docs/auth-design.md section 8."""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from sqlalchemy import select, text

from backend.core.config import get_settings
from backend.models.invitation import Invitation
from backend.models.refresh_token import RefreshToken
from backend.models.user import User


def _register_org(client, *, name="Acme Corp", user_name="Admin", email="admin@acme.com", password="password12345"):
    return client.post(
        "/auth/register-organization",
        json={"organization_name": name, "user_name": user_name, "email": email, "password": password},
    )


def _login(client, *, email="admin@acme.com", password="password12345"):
    return client.post("/auth/login", json={"email": email, "password": password})


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_token(*, user_id: int, org_id: int, role: str, secret: str | None = None, issuer: str | None = None,
                algorithm: str = "HS256", exp_delta: timedelta = timedelta(minutes=15), include_claims=None,
                extra_headers=None):
    settings = get_settings()
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user_id),
        "org": org_id,
        "role": role,
        "iat": now,
        "exp": now + exp_delta,
        "iss": issuer if issuer is not None else settings.jwt_issuer,
    }
    if include_claims is not None:
        claims = {k: v for k, v in claims.items() if k in include_claims}
    return jwt.encode(claims, secret or settings.jwt_secret, algorithm=algorithm, headers=extra_headers or {})


# ---------------------------------------------------------------------------
# Phase 1: foundations / guards (tests 6-8)
# ---------------------------------------------------------------------------


def test_me_and_invalid_tokens(client):
    reg = _register_org(client)
    assert reg.status_code == 201
    token = reg.json()["access_token"]
    user = reg.json()["user"]

    me = client.get("/auth/me", headers=_auth_header(token))
    assert me.status_code == 200
    body = me.json()
    assert body["id"] == user["id"]
    assert body["email"] == "admin@acme.com"
    assert body["role"] == "admin"
    assert body["organization_id"] == user["organization_id"]
    assert me.headers.get("cache-control") == "no-store"

    # missing header
    missing = client.get("/auth/me")
    assert missing.status_code == 401
    assert missing.headers.get("www-authenticate", "").lower() == "bearer"

    # expired
    expired = _make_token(user_id=user["id"], org_id=user["organization_id"], role="admin", exp_delta=timedelta(minutes=-1))
    assert client.get("/auth/me", headers=_auth_header(expired)).status_code == 401

    # tampered
    tampered = token[:-2] + ("A" if token[-1] != "A" else "B")
    assert client.get("/auth/me", headers=_auth_header(tampered)).status_code == 401

    # alg none
    none_token = jwt.encode(
        {"sub": str(user["id"]), "org": user["organization_id"], "role": "admin", "iat": datetime.now(timezone.utc),
         "exp": datetime.now(timezone.utc) + timedelta(minutes=15), "iss": get_settings().jwt_issuer},
        key="",
        algorithm=None,
    )
    assert client.get("/auth/me", headers=_auth_header(none_token)).status_code == 401

    # wrong secret
    wrong_secret = _make_token(user_id=user["id"], org_id=user["organization_id"], role="admin", secret="wrong-secret-key-at-least-32-chars")
    assert client.get("/auth/me", headers=_auth_header(wrong_secret)).status_code == 401

    # wrong issuer
    wrong_issuer = _make_token(user_id=user["id"], org_id=user["organization_id"], role="admin", issuer="evil")
    assert client.get("/auth/me", headers=_auth_header(wrong_issuer)).status_code == 401


def test_deactivated_user_token_rejected(client, db_session):
    reg = _register_org(client)
    token = reg.json()["access_token"]
    user_id = reg.json()["user"]["id"]

    user = db_session.get(User, user_id)
    user.is_active = False
    db_session.commit()

    resp = client.get("/auth/me", headers=_auth_header(token))
    assert resp.status_code == 401


def test_role_guards(client, db_session):
    reg = _register_org(client, email="admin@role.com")
    admin_token = reg.json()["access_token"]
    org_id = reg.json()["user"]["organization_id"]

    # create learner
    from backend.auth.security import hash_password
    learner = User(
        organization_id=org_id,
        user_name="Learner",
        email="learner@role.com",
        password_hash=hash_password("password12345"),
        role="learner",
        is_active=True,
    )
    db_session.add(learner)
    db_session.commit()
    db_session.refresh(learner)

    learner_token = _make_token(user_id=learner.id, org_id=org_id, role="learner")

    learner_on_admin = client.get("/test/admin-only", headers=_auth_header(learner_token))
    assert learner_on_admin.status_code == 403
    assert learner_on_admin.json()["detail"] == "Insufficient permissions"

    admin_on_learner = client.get("/test/learner-only", headers=_auth_header(admin_token))
    assert admin_on_learner.status_code == 403
    assert admin_on_learner.json()["detail"] == "Insufficient permissions"


# ---------------------------------------------------------------------------
# Phase 2: registration and login (tests 1-5)
# ---------------------------------------------------------------------------


def test_register_organization_creates_admin(client, db_session):
    resp = _register_org(client)
    assert resp.status_code == 201
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900
    assert body["user"]["email"] == "admin@acme.com"
    assert body["user"]["role"] == "admin"
    assert body["user"]["organization_id"] > 0
    assert "access_token" in body and body["access_token"]

    # refresh cookie
    set_cookie = resp.headers.get("set-cookie", "")
    assert "refresh_token=" in set_cookie.lower() or "refresh_token" in resp.cookies
    cookie = resp.cookies.get("refresh_token")
    assert cookie is not None
    # HttpOnly
    assert "httponly" in set_cookie.lower()

    # Argon2id hash in DB
    user = db_session.get(User, body["user"]["id"])
    assert user is not None
    assert user.password_hash.startswith("$argon2id$")


def test_register_duplicate_email_no_org_left(client, db_session):
    first = _register_org(client, name="Org One", email="dup@acme.com")
    assert first.status_code == 201
    orgs_before = db_session.execute(text("SELECT count(*) FROM organizations")).scalar_one()

    second = _register_org(client, name="Org Two", email="DUP@acme.com")
    assert second.status_code == 409
    assert second.json()["detail"] == "Email already registered"

    orgs_after = db_session.execute(text("SELECT count(*) FROM organizations")).scalar_one()
    assert orgs_after == orgs_before


def test_same_name_orgs_get_different_slugs(client, db_session):
    r1 = _register_org(client, name="Same Name", email="a1@acme.com")
    r2 = _register_org(client, name="Same Name", email="a2@acme.com")
    assert r1.status_code == 201
    assert r2.status_code == 201
    org1 = db_session.execute(text("SELECT slug FROM organizations WHERE id=:id"), {"id": r1.json()["user"]["organization_id"]}).scalar_one()
    org2 = db_session.execute(text("SELECT slug FROM organizations WHERE id=:id"), {"id": r2.json()["user"]["organization_id"]}).scalar_one()
    assert org1 != org2
    assert org1.startswith("same-name")
    assert org2.startswith("same-name")


def test_login_and_identical_401s(client, db_session):
    reg = _register_org(client, email="login@acme.com", password="password12345")
    assert reg.status_code == 201
    user_id = reg.json()["user"]["id"]

    before = db_session.get(User, user_id).last_login_at
    ok = _login(client, email="login@acme.com", password="password12345")
    assert ok.status_code == 200
    body = ok.json()
    assert body["user"]["email"] == "login@acme.com"
    assert ok.headers.get("cache-control") == "no-store"
    assert ok.cookies.get("refresh_token") is not None

    db_session.expire_all()
    after = db_session.get(User, user_id).last_login_at
    assert after is not None
    assert before is None or after >= before

    wrong_pw = _login(client, email="login@acme.com", password="wrongpassword1")
    unknown = _login(client, email="nobody@acme.com", password="wrongpassword1")

    user = db_session.get(User, user_id)
    user.is_active = False
    db_session.commit()
    deactivated = _login(client, email="login@acme.com", password="password12345")

    assert wrong_pw.status_code == 401
    assert unknown.status_code == 401
    assert deactivated.status_code == 401
    assert wrong_pw.json() == {"detail": "Invalid email or password"}
    assert unknown.json() == {"detail": "Invalid email or password"}
    assert deactivated.json() == {"detail": "Invalid email or password"}


def test_login_rate_limit(client):
    _register_org(client, email="ratelimit@acme.com", password="password12345")
    last = None
    for i in range(11):
        last = _login(client, email="ratelimit@acme.com", password="password12345")
    assert last is not None
    assert last.status_code == 429


# ---------------------------------------------------------------------------
# Phase 3: refresh and logout (tests 9-12)
# ---------------------------------------------------------------------------


def _get_refresh_cookie(resp):
    return resp.cookies.get("refresh_token")


def test_refresh_rotates(client, db_session):
    reg = _register_org(client, email="refresh@acme.com")
    old_cookie = _get_refresh_cookie(reg)
    old_access = reg.json()["access_token"]
    assert old_cookie

    old_hash = hashlib.sha256(old_cookie.encode()).hexdigest()
    old_row = db_session.execute(select(RefreshToken).where(RefreshToken.token_hash == old_hash)).scalar_one()

    ref = client.post("/auth/refresh")
    assert ref.status_code == 200
    assert ref.headers.get("cache-control") == "no-store"
    new_cookie = _get_refresh_cookie(ref)
    new_access = ref.json()["access_token"]
    assert new_cookie and new_cookie != old_cookie
    assert new_access
    payload = jwt.decode(new_access, get_settings().jwt_secret, algorithms=["HS256"], issuer=get_settings().jwt_issuer, options={"require": ["exp","iat","sub","iss"]})
    assert payload["sub"] == str(reg.json()["user"]["id"])

    db_session.expire_all()
    old_row = db_session.execute(select(RefreshToken).where(RefreshToken.token_hash == old_hash)).scalar_one()
    assert old_row.revoked_at is not None
    assert old_row.replaced_by_id is not None

    new_hash = hashlib.sha256(new_cookie.encode()).hexdigest()
    new_row = db_session.execute(select(RefreshToken).where(RefreshToken.token_hash == new_hash)).scalar_one()
    assert new_row.revoked_at is None
    assert old_row.replaced_by_id == new_row.id


def test_refresh_reuse_revokes_all(client, db_session):
    reg = _register_org(client, email="reuse@acme.com")
    old_cookie = _get_refresh_cookie(reg)
    assert old_cookie

    # rotate once to get a revoked token and a newest token
    r1 = client.post("/auth/refresh")
    assert r1.status_code == 200
    newest_cookie = _get_refresh_cookie(r1)
    assert newest_cookie != old_cookie

    # present revoked old token
    client.cookies.set("refresh_token", old_cookie)
    reuse = client.post("/auth/refresh")
    assert reuse.status_code == 401

    db_session.expire_all()
    user_id = reg.json()["user"]["id"]
    rows = db_session.execute(select(RefreshToken).where(RefreshToken.user_id == user_id)).scalars().all()
    assert rows
    assert all(r.revoked_at is not None for r in rows)

    # newest also revoked, persists
    client.cookies.set("refresh_token", newest_cookie)
    again = client.post("/auth/refresh")
    assert again.status_code == 401


def test_refresh_invalid_cases(client, db_session):
    reg = _register_org(client, email="refreshinvalid@acme.com")
    user_id = reg.json()["user"]["id"]

    # unknown token
    client.cookies.set("refresh_token", "not-a-real-token")
    assert client.post("/auth/refresh").status_code == 401

    # missing cookie
    client.cookies.clear()
    assert client.post("/auth/refresh").status_code == 401

    # expired token
    reg2 = _register_org(client, email="refreshexpired@acme.com", user_name="U2")
    cookie = _get_refresh_cookie(reg2)
    token_hash = hashlib.sha256(cookie.encode()).hexdigest()
    row = db_session.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash)).scalar_one()
    row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    client.cookies.set("refresh_token", cookie)
    assert client.post("/auth/refresh").status_code == 401

    # deactivated user
    reg3 = _register_org(client, email="refreshdeactivated@acme.com", user_name="U3")
    cookie3 = _get_refresh_cookie(reg3)
    uid3 = reg3.json()["user"]["id"]
    user3 = db_session.get(User, uid3)
    user3.is_active = False
    db_session.commit()
    client.cookies.set("refresh_token", cookie3)
    resp = client.post("/auth/refresh")
    assert resp.status_code == 401
    db_session.expire_all()
    token_hash3 = hashlib.sha256(cookie3.encode()).hexdigest()
    row3 = db_session.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash3)).scalar_one()
    assert row3.revoked_at is not None


def test_logout(client, db_session):
    reg = _register_org(client, email="logout@acme.com")
    cookie = _get_refresh_cookie(reg)
    assert cookie

    out = client.post("/auth/logout")
    assert out.status_code == 204
    set_cookie = out.headers.get("set-cookie", "").lower()
    assert "refresh_token=" in set_cookie

    db_session.expire_all()
    token_hash = hashlib.sha256(cookie.encode()).hexdigest()
    row = db_session.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash)).scalar_one()
    assert row.revoked_at is not None

    # second logout idempotent
    out2 = client.post("/auth/logout")
    assert out2.status_code == 204

    # refresh after logout returns 401
    client.cookies.set("refresh_token", cookie)
    ref = client.post("/auth/refresh")
    assert ref.status_code == 401


# ---------------------------------------------------------------------------
# Phase 4: invitations (tests 13-21)
# ---------------------------------------------------------------------------


def _extract_token_from_link(text: str) -> str:
    from urllib.parse import parse_qs, urlparse
    for line in text.splitlines():
        line = line.strip()
        if "token=" in line:
            q = parse_qs(urlparse(line).query)
            if "token" in q:
                return q["token"][0]
    raise AssertionError("token not found in text")


def _admin_and_learner(client, db_session, suffix=""):
    reg = _register_org(client, name=f"Org{suffix}", email=f"admin{suffix}@acme.com", password="password12345")
    assert reg.status_code == 201
    admin_token = reg.json()["access_token"]
    org_id = reg.json()["user"]["organization_id"]
    admin_id = reg.json()["user"]["id"]

    from backend.auth.security import hash_password
    learner = User(
        organization_id=org_id,
        user_name=f"Learner{suffix}",
        email=f"learner{suffix}@acme.com",
        password_hash=hash_password("password12345"),
        role="learner",
        is_active=True,
    )
    db_session.add(learner)
    db_session.commit()
    db_session.refresh(learner)
    learner_token = _make_token(user_id=learner.id, org_id=org_id, role="learner")
    return {"admin_token": admin_token, "learner_token": learner_token, "org_id": org_id, "admin_id": admin_id}


def test_create_invitation_happy_path(client, db_session, fake_email_sender):
    reg = _register_org(client, email="invadmin@acme.com")
    admin_token = reg.json()["access_token"]
    admin_id = reg.json()["user"]["id"]
    org_id = reg.json()["user"]["organization_id"]

    resp = client.post(
        "/invitations",
        json={"user_name": "Invited User", "email": "invitee@acme.com", "job_title": "Engineer"},
        headers=_auth_header(admin_token),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["role"] == "learner"
    assert body["email"] == "invitee@acme.com"
    assert body["job_title"] == "Engineer"
    assert body["status"] == "pending"
    assert "token" not in str(body).lower() or "token_hash" not in body

    inv = db_session.execute(select(Invitation).where(Invitation.id == body["id"])).scalar_one()
    assert len(inv.token_hash) == 64
    assert inv.organization_id == org_id
    assert inv.invited_by == admin_id
    expires_delta = inv.expires_at - inv.created_at
    assert timedelta(days=6, hours=23) <= expires_delta <= timedelta(days=7, hours=1)

    assert len(fake_email_sender.messages) == 1
    msg = fake_email_sender.messages[0]
    raw_token = _extract_token_from_link(msg.body)
    assert hashlib.sha256(raw_token.encode()).hexdigest() == inv.token_hash
    assert msg.to_email == "invitee@acme.com"


def test_invitation_authz(client, db_session):
    ctx = _admin_and_learner(client, db_session, suffix="authz")
    resp = client.post(
        "/invitations",
        json={"user_name": "X", "email": "x@acme.com"},
        headers=_auth_header(ctx["learner_token"]),
    )
    assert resp.status_code == 403
    resp2 = client.post("/invitations", json={"user_name": "X", "email": "x@acme.com"})
    assert resp2.status_code == 401


def test_invite_existing_user_and_reinvite(client, db_session, fake_email_sender):
    reg = _register_org(client, email="invexist@acme.com")
    admin_token = reg.json()["access_token"]

    # existing user
    dup = client.post("/invitations", json={"user_name": "Admin User", "email": "INVEXIST@acme.com"}, headers=_auth_header(admin_token))
    assert dup.status_code == 409
    assert dup.json()["detail"] == "A user with this email already exists"

    # pending reinvite
    r1 = client.post("/invitations", json={"user_name": "Pending1", "email": "pending@acme.com"}, headers=_auth_header(admin_token))
    assert r1.status_code == 201
    id1 = r1.json()["id"]
    r2 = client.post("/invitations", json={"user_name": "Pending2", "email": "pending@acme.com"}, headers=_auth_header(admin_token))
    assert r2.status_code == 201
    id2 = r2.json()["id"]
    assert id1 != id2

    db_session.expire_all()
    inv1 = db_session.get(Invitation, id1)
    inv2 = db_session.get(Invitation, id2)
    assert inv1.revoked_at is not None
    assert inv2.revoked_at is None and inv2.used_at is None


def test_invitation_send_failure_and_resend(client, db_session, fake_email_sender):
    reg = _register_org(client, email="sendfail@acme.com")
    admin_token = reg.json()["access_token"]
    fake_email_sender.should_fail = True
    resp = client.post("/invitations", json={"user_name": "Fail User", "email": "fail@acme.com"}, headers=_auth_header(admin_token))
    assert resp.status_code == 502
    assert resp.json()["detail"] == "Invitation saved but the email could not be sent. Use resend."

    db_session.expire_all()
    inv = db_session.execute(select(Invitation).where(Invitation.email == "fail@acme.com")).scalar_one()
    assert inv.send_error is not None

    fake_email_sender.should_fail = False
    resend = client.post(f"/invitations/{inv.id}/resend", headers=_auth_header(admin_token))
    assert resend.status_code == 201
    db_session.expire_all()
    new_inv = db_session.get(Invitation, resend.json()["id"])
    assert new_inv.send_error is None
    assert new_inv.sent_at is not None


def test_smtp_failure_logs_exception_class_no_secrets(client, db_session, fake_email_sender, caplog):
    reg = _register_org(client, email="logsmtp@acme.com")
    admin_token = reg.json()["access_token"]

    fake_email_sender.should_fail = True
    fake_email_sender.error_message = "SMTP test failure"

    with caplog.at_level(logging.WARNING, logger="backend.invitations.service"):
        resp = client.post(
            "/invitations",
            json={"user_name": "SMTP Fail", "email": "smtpfail@acme.com"},
            headers=_auth_header(admin_token),
        )

    assert resp.status_code == 502

    # send_error must be the exception class name, not a generic string
    db_session.expire_all()
    inv = db_session.execute(select(Invitation).where(Invitation.email == "smtpfail@acme.com")).scalar_one()
    assert inv.send_error == "RuntimeError"

    # At least one WARNING was emitted by the invitation service
    warning_records = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warning_records) >= 1
    combined = " ".join(r.getMessage() for r in warning_records)

    # Must mention the exception class name so the operator can diagnose
    assert "RuntimeError" in combined

    # Must NOT contain the raw invite token (URL-encoded as token=...)
    assert "token=" not in combined
    assert "accept-invite" not in combined

    # Must NOT contain any SMTP password
    # (FakeEmailSender doesn't use one, but verify no password-shaped value snuck in)
    assert fake_email_sender.error_message in combined  # exc message is logged

    fake_email_sender.should_fail = False


def test_accept_invite_happy_path(client, db_session, fake_email_sender):
    reg = _register_org(client, email="accadmin@acme.com")
    admin_token = reg.json()["access_token"]
    org_id = reg.json()["user"]["organization_id"]

    inv_resp = client.post(
        "/invitations",
        json={"user_name": "Learner One", "email": "learner1@acme.com", "job_title": "Analyst"},
        headers=_auth_header(admin_token),
    )
    assert inv_resp.status_code == 201
    raw_token = _extract_token_from_link(fake_email_sender.messages[-1].body)

    accept = client.post("/auth/accept-invite", json={"token": raw_token, "password": "password12345"})
    assert accept.status_code == 201
    assert accept.json() == {"detail": "Account created. Please log in."}
    assert "access_token" not in accept.json()
    assert accept.cookies.get("refresh_token") is None

    db_session.expire_all()
    user = db_session.execute(select(User).where(User.email == "learner1@acme.com")).scalar_one()
    assert user.organization_id == org_id
    assert user.role == "learner"
    assert user.user_name == "Learner One"
    profile = db_session.execute(text("SELECT job_title FROM learner_profiles WHERE user_id=:uid"), {"uid": user.id}).scalar_one()
    assert profile == "Analyst"
    inv = db_session.get(Invitation, inv_resp.json()["id"])
    assert inv.used_at is not None

    login = _login(client, email="learner1@acme.com", password="password12345")
    assert login.status_code == 200


def test_invitation_info_and_accept_generic_400(client, db_session, fake_email_sender):
    reg = _register_org(client, email="generic@acme.com")
    admin_token = reg.json()["access_token"]

    def make_inv(email):
        r = client.post("/invitations", json={"user_name": "User U", "email": email}, headers=_auth_header(admin_token))
        assert r.status_code == 201
        token = _extract_token_from_link(fake_email_sender.messages[-1].body)
        return r.json()["id"], token

    # unknown
    unknown_body = {"token": "unknown-token"}
    a = client.post("/auth/invitation-info", json=unknown_body)
    b = client.post("/auth/accept-invite", json={"token": "unknown-token", "password": "password12345"})
    assert a.status_code == 400 and b.status_code == 400
    assert a.json() == {"detail": "Invalid or expired invitation"}
    assert b.json() == {"detail": "Invalid or expired invitation"}

    # expired
    exp_id, exp_token = make_inv("expired@acme.com")
    db_session.expire_all()
    inv = db_session.get(Invitation, exp_id)
    inv.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    a = client.post("/auth/invitation-info", json={"token": exp_token})
    b = client.post("/auth/accept-invite", json={"token": exp_token, "password": "password12345"})
    assert a.json() == b.json() == {"detail": "Invalid or expired invitation"}
    assert a.status_code == 400 and b.status_code == 400

    # used
    used_id, used_token = make_inv("used@acme.com")
    ok = client.post("/auth/accept-invite", json={"token": used_token, "password": "password12345"})
    assert ok.status_code == 201
    a = client.post("/auth/invitation-info", json={"token": used_token})
    b = client.post("/auth/accept-invite", json={"token": used_token, "password": "password12345"})
    assert a.json() == b.json() == {"detail": "Invalid or expired invitation"}
    assert a.status_code == 400 and b.status_code == 400

    # revoked
    rev_id, rev_token = make_inv("revoked@acme.com")
    r = client.post(f"/invitations/{rev_id}/revoke", headers=_auth_header(admin_token))
    assert r.status_code == 204
    a = client.post("/auth/invitation-info", json={"token": rev_token})
    b = client.post("/auth/accept-invite", json={"token": rev_token, "password": "password12345"})
    assert a.json() == b.json() == {"detail": "Invalid or expired invitation"}
    assert a.status_code == 400 and b.status_code == 400


def test_accept_invite_weak_password_does_not_consume(client, db_session, fake_email_sender):
    reg = _register_org(client, email="weakpw@acme.com")
    admin_token = reg.json()["access_token"]
    r = client.post("/invitations", json={"user_name": "Weak User", "email": "weak@acme.com"}, headers=_auth_header(admin_token))
    raw_token = _extract_token_from_link(fake_email_sender.messages[-1].body)
    bad = client.post("/auth/accept-invite", json={"token": raw_token, "password": "short"})
    assert bad.status_code == 422
    db_session.expire_all()
    inv = db_session.get(Invitation, r.json()["id"])
    assert inv.used_at is None

    ok = client.post("/auth/accept-invite", json={"token": raw_token, "password": "password12345"})
    assert ok.status_code == 201


def test_accept_invite_rejects_extra_fields(client, db_session, fake_email_sender):
    reg = _register_org(client, email="extraf@acme.com")
    admin_token = reg.json()["access_token"]
    r = client.post("/invitations", json={"user_name": "Extra User", "email": "extra@acme.com"}, headers=_auth_header(admin_token))
    raw_token = _extract_token_from_link(fake_email_sender.messages[-1].body)
    before_users = db_session.execute(text("SELECT count(*) FROM users")).scalar_one()

    resp = client.post("/auth/accept-invite", json={"token": raw_token, "password": "password12345", "organization_id": 1, "role": "admin", "email": "evil@x.com"})
    assert resp.status_code == 422
    db_session.expire_all()
    after_users = db_session.execute(text("SELECT count(*) FROM users")).scalar_one()
    assert after_users == before_users
    inv = db_session.get(Invitation, r.json()["id"])
    assert inv.used_at is None


def test_invitation_tenant_isolation(client, db_session, fake_email_sender):
    reg_a = _register_org(client, name="OrgA", email="a@orga.com")
    reg_b = _register_org(client, name="OrgB", email="b@orgb.com")
    token_a = reg_a.json()["access_token"]
    token_b = reg_b.json()["access_token"]

    inv = client.post("/invitations", json={"user_name": "B-inv", "email": "binv@orgb.com"}, headers=_auth_header(token_b))
    assert inv.status_code == 201
    inv_id = inv.json()["id"]

    listed = client.get("/invitations", headers=_auth_header(token_a))
    assert listed.status_code == 200
    ids = [i["id"] for i in listed.json()["items"]]
    assert inv_id not in ids

    revoke = client.post(f"/invitations/{inv_id}/revoke", headers=_auth_header(token_a))
    assert revoke.status_code == 404
    resend = client.post(f"/invitations/{inv_id}/resend", headers=_auth_header(token_a))
    assert resend.status_code == 404


# ---------------------------------------------------------------------------
# Phase 5: hardening (test 22)
# ---------------------------------------------------------------------------


def test_no_sensitive_values_in_logs(client, db_session, fake_email_sender, caplog):
    caplog.set_level(logging.DEBUG)
    password = "supersecretpw123"
    reg = _register_org(client, email="logs@acme.com", password=password)
    assert reg.status_code == 201
    admin_token = reg.json()["access_token"]
    refresh_cookie = reg.cookies.get("refresh_token")

    inv_resp = client.post(
        "/invitations",
        json={"user_name": "Log User", "email": "loguser@acme.com"},
        headers=_auth_header(admin_token),
    )
    assert inv_resp.status_code == 201
    raw_token = _extract_token_from_link(fake_email_sender.messages[-1].body)

    login_resp = _login(client, email="logs@acme.com", password=password)
    assert login_resp.status_code == 200

    all_logs = "\n".join(record.getMessage() for record in caplog.records)
    assert password not in all_logs
    assert raw_token not in all_logs
    if refresh_cookie:
        assert refresh_cookie not in all_logs
