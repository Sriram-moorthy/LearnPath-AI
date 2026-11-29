# LearnPath AI: Auth System Design (MVP)

Version 1.0 · 2026-11-25 · FastAPI · SQLAlchemy 2.x · PostgreSQL · pytest

Scope: authentication (login, tokens, logout), authorization (roles), company registration, and invite-only learner onboarding. Schema source of truth is `docs/db-design.md` (v1.1).

---

## 0. Instructions for Claude Code

1. Read `docs/db-design.md` fully first, then this file. The database schema is **frozen**: do not add, rename or drop tables or columns, and do not write a new migration. If auth seems to need a schema change, **stop and ask the user**.
2. If anything here is unclear, contradictory or conflicts with the existing code, **stop and ask**. Do not guess.
3. **Follow the existing project:** inspect `backend/` first (folder layout, `db.py`, how sessions are created, sync vs async, how settings are loaded, existing test fixtures in `tests/conftest.py`) and match it. The existing code uses a synchronous SQLAlchemy engine with `psycopg2`. Layering is `router -> service -> repository -> model`.
4. Use these libraries: `PyJWT` (not python-jose), `argon2-cffi`, `pydantic-settings`, `email-validator` (for `EmailStr`), `slowapi` (rate limiting). Add them to `pyproject.toml`. Use the standard library `smtplib` for email.
5. Scope is **only** what is in this file. Do not build course, module, assessment, enrollment, path, progress or email-queue features.
6. Work in the phases in section 11. Run the full test suite after each phase. Do **not** run `git commit`; the user will review the changes first.
7. Never write real secrets into files. Update `.env.example` with the new variable names and safe placeholders only.

---

## 1. Decisions already made (do not revisit)

- Two roles: `admin` (the company itself, one per company in the MVP) and `learner`.
- **Access token:** JWT, 15 minutes. **Refresh token:** opaque random string stored hashed in `refresh_tokens`, 7 days, rotated on every use, with reuse detection.
- The refresh token lives only in an **HttpOnly cookie**. The access token is returned in the JSON body and kept in memory by the frontend.
- `get_current_user` trusts the token claims **and** does one primary-key lookup per request to confirm the user still exists and `is_active = true`, so deactivation takes effect immediately.
- **No password change and no password reset** in the MVP (README known gap).
- Logout revokes the refresh token and clears the cookie. There is **no** access-token blocklist.
- Learners join only through invitations (set-password link). Invitations are **learner-only** in the MVP.

---

## 2. Configuration (environment variables via pydantic-settings)

| Variable | Default | Notes |
|---|---|---|
| `JWT_SECRET` | none | **Required.** At least 32 characters. The app must refuse to start if it is missing or shorter |
| `JWT_ALGORITHM` | `HS256` | Fixed. Only this algorithm is ever accepted |
| `JWT_ISSUER` | `learnpath-ai` | |
| `ACCESS_TOKEN_TTL_MINUTES` | `15` | |
| `REFRESH_TOKEN_TTL_DAYS` | `7` | |
| `INVITATION_TTL_DAYS` | `7` | |
| `PASSWORD_MIN_LENGTH` | `10` | |
| `REFRESH_COOKIE_NAME` | `refresh_token` | |
| `REFRESH_COOKIE_PATH` | `/auth` | Must match the path the **browser** sees (it will differ if the frontend proxies the API under a prefix such as `/api`) |
| `COOKIE_SECURE` | `true` | Set `false` only for local HTTP development |
| `COOKIE_SAMESITE` | `lax` | `lax`, `strict` or `none` |
| `COOKIE_DOMAIN` | unset | Optional |
| `CORS_ORIGINS` | none | Comma-separated exact origins. Never `*` |
| `FRONTEND_URL` | none | Used to build invitation links |
| `LOGIN_RATE_LIMIT` | `10/minute` | slowapi syntax, per client IP |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS` | none | Mailtrap or similar in development |

---

## 3. Files and structure

Adapt names to the existing layout. Expected pieces:

- `backend/core/config.py` (settings), if not already present.
- `backend/auth/security.py`: password hashing, JWT encode/decode, token generation and hashing. **No database access in this file.**
- `backend/auth/dependencies.py`: `get_current_user`, `require_role`, `CurrentUser`.
- `backend/auth/schemas.py`, `backend/auth/service.py`, `backend/auth/router.py`.
- `backend/invitations/` router, service and schemas for admin invitation management.
- Repositories: organization, user, learner_profile, refresh_token, invitation (follow the existing repository pattern).
- `backend/services/email_sender.py`: an `EmailSender` interface with an SMTP implementation. Tests use a fake implementation that records messages.
- Register the routers and CORS in the app factory or `main.py`.

---

## 4. Security primitives (`security.py`)

- **Password hashing:** `argon2.PasswordHasher()` (Argon2id by default). `hash_password`, `verify_password` (returns bool, never raises on mismatch).
- **Dummy hash:** a module-level hash used to run a verify when the email is unknown, so response time does not reveal whether an email exists.
- **Access token:** `create_access_token(user_id, organization_id, role)` encodes claims `sub` (user id as string), `org` (int), `role`, `iat`, `exp` (now + `ACCESS_TOKEN_TTL_MINUTES`), `iss`. Algorithm `HS256`.
- **Decoding:** `decode_access_token(token)` must call `jwt.decode` with `algorithms=["HS256"]` (a fixed list), `issuer=JWT_ISSUER`, and `options={"require": ["exp", "iat", "sub", "iss"]}`. Any failure (bad signature, expired, wrong issuer, missing claim, `alg: none`, malformed) raises one internal `InvalidTokenError`, which the dependency turns into 401. Never trust the unverified header.
- **Opaque tokens:** `generate_refresh_token()` returns `secrets.token_urlsafe(48)`. `generate_invitation_token()` returns `secrets.token_urlsafe(32)`. `hash_token(raw)` returns the SHA-256 hex digest (64 chars). The database stores only the hash.
- All datetimes are timezone-aware UTC (`datetime.now(timezone.utc)`).

---

## 5. Endpoints

### Conventions
- JSON errors use FastAPI's `{"detail": "..."}`.
- Auth and token responses carry `Cache-Control: no-store`.
- Request schemas for auth and invitations use `model_config = ConfigDict(extra="forbid")`, so a body containing `organization_id`, `role` or similar returns 422 and changes nothing.
- Emails are stripped and lowercased before any lookup or insert.
- Passwords: minimum `PASSWORD_MIN_LENGTH` characters, maximum 128.
- Token response shape (used by register-organization and login):
  `{"access_token": "...", "token_type": "bearer", "expires_in": <seconds>, "user": {"id", "user_name", "email", "role", "organization_id"}}`
- Never include `password_hash` or any token hash in any response.
- Services own the transaction: commit once on success, roll back on any exception. **Exception:** the refresh reuse-detection path (see `/auth/refresh`) must commit its revocations before returning 401.

### 5.1 `POST /auth/register-organization` (public)
- Body: `organization_name` (2 to 255 chars), `user_name` (2 to 255), `email`, `password`.
- In **one transaction**: generate the slug (lowercase, runs of non-alphanumeric characters replaced by `-`, trimmed of `-`, truncated to 200 chars, `org` if empty; on collision append `-` plus 4 random lowercase alphanumeric characters, retrying up to 5 times), insert the organization, insert the user with `role = 'admin'`, `is_active = true`, Argon2id hash. Set `last_login_at = now`.
- If the email already exists (any casing, caught as a unique violation or checked first): roll back everything and return **409** `"Email already registered"`. No organization row may remain.
- Then create a refresh token (section 5.3 rules) and return **201** with the token response and the refresh cookie.

### 5.2 `POST /auth/login` (public, rate limited)
- Body: `email`, `password`. Apply `LOGIN_RATE_LIMIT` per client IP (429 when exceeded).
- Look up the user by email. If not found: run the dummy verify, then return **401** `"Invalid email or password"`.
- If the password is wrong **or** the user has `is_active = false`: return the **same** 401 body. Do not reveal which case it was.
- On success: set `last_login_at = now`, create a refresh token, return **200** with the token response and the refresh cookie.

### 5.3 Refresh token creation (shared helper)
- Generate a raw token, store `token_hash`, `expires_at = now + REFRESH_TOKEN_TTL_DAYS`, `user_id`.
- Set the cookie: name `REFRESH_COOKIE_NAME`, `httponly=True`, `secure=COOKIE_SECURE`, `samesite=COOKIE_SAMESITE`, `path=REFRESH_COOKIE_PATH`, `domain=COOKIE_DOMAIN`, `max_age = REFRESH_TOKEN_TTL_DAYS * 86400`.

### 5.4 `POST /auth/refresh` (cookie only, no body)
1. No cookie: **401**.
2. Hash the cookie value and load the `refresh_tokens` row with `SELECT ... FOR UPDATE`. Not found: **401** and clear the cookie.
3. **Reuse detection:** if `revoked_at IS NOT NULL`, set `revoked_at = now` on **all** of that user's non-revoked refresh tokens, **commit**, clear the cookie and return **401**. (This must not be rolled back.)
4. If `expires_at <= now`: **401**, clear the cookie.
5. Load the user. If missing or `is_active = false`: revoke this token, commit, clear the cookie, **401**.
6. **Rotate** in the same transaction: insert a new refresh token row, set the old row's `revoked_at = now` and `replaced_by_id = new.id`.
7. Return **200** with a new access token (token response shape) and a new refresh cookie.

Note for the README: two browser tabs refreshing at the same moment will trigger reuse detection and log the user out. The frontend should send only one refresh request at a time. A grace window is out of scope.

### 5.5 `POST /auth/logout` (cookie only)
- The refresh cookie is the credential, so this works even when the access token has expired.
- If the cookie matches a row that is not revoked, set `revoked_at = now`. In every case clear the cookie (same path, domain, secure and samesite attributes as when it was set) and return **204**. It is idempotent.

### 5.6 `GET /auth/me` (any logged-in user)
- Returns `{"id", "user_name", "email", "role", "organization_id"}` for the current user.

### 5.7 `POST /auth/invitation-info` (public)
- Body: `token`. Hash it, look up the invitation. If it is missing, used, revoked or expired, return the **generic 400** `"Invalid or expired invitation"`.
- Otherwise return `{"user_name", "email", "organization_name"}` so the frontend can show the set-password form. The raw token travels in the body, never in the URL.

### 5.8 `POST /auth/accept-invite` (public)
- Body: `token`, `password`.
- Hash the token and load the invitation with `SELECT ... FOR UPDATE`. Missing, used, revoked or expired: the **same generic 400** `"Invalid or expired invitation"`. Validate the password after this check; a weak password returns 422 and **does not** consume the invitation.
- In **one transaction**: insert the `users` row (`organization_id`, `user_name`, `email`, `role` all copied from the invitation, Argon2id hash, `is_active = true`); insert `learner_profiles` (`user_id`, `job_title` from the invitation); set `invitations.used_at = now`.
- If a user with that email already exists by now: roll back and return the same generic 400.
- Return **201** `{"detail": "Account created. Please log in."}`. Do **not** issue tokens here.

### 5.9 Invitation management (admin only, `require_role("admin")`)
All queries are scoped by `CurrentUser.organization_id`.

- `POST /invitations`: body `user_name` (2 to 255), `email`, optional `job_title` (max 255). `role` is **always** `'learner'` and is never accepted from the request. Steps:
  1. If a `users` row with that email exists: **409** `"A user with this email already exists"`.
  2. In one transaction: set `revoked_at = now` on any pending invitation for that email (pending means `used_at IS NULL AND revoked_at IS NULL`, which includes expired ones), then insert the new row with `organization_id` and `invited_by` from `CurrentUser`, `token_hash`, `expires_at = now + INVITATION_TTL_DAYS`. Commit.
  3. Send the email **after** the commit through `EmailSender`, with the link `{FRONTEND_URL}/accept-invite?token=<raw token>`. Subject: `You've been invited to <organization_name> on LearnPath AI`. Body: plain text with the link and the expiry date.
  4. On success set `sent_at = now`, `send_error = NULL`. On failure store a short `send_error` (no tokens in it), and return **502** `{"detail": "Invitation saved but the email could not be sent. Use resend."}`.
  5. On success return **201** with the invitation (id, user_name, email, role, job_title, status, expires_at, sent_at, created_at). Never return the token.
- `GET /invitations`: paginated (`page` default 1, `page_size` default 20, max 100), optional `status` filter (`pending`, `used`, `revoked`, `expired`). The status is derived: `used` if `used_at` is set, `revoked` if `revoked_at` is set, `expired` if pending and `expires_at <= now`, else `pending`. Response `{items, total, page, page_size}`.
- `POST /invitations/{id}/revoke`: **404** if not found or in another organization. **409** if already used or revoked. Otherwise set `revoked_at = now` and return 204.
- `POST /invitations/{id}/resend`: **404** if not found or in another organization. **409** if used. Otherwise, in one transaction revoke the old row if it is pending and insert a new row copying `user_name`, `email`, `role`, `job_title`; then send the email exactly as in step 3 and 4 above.
- Bulk CSV invites are **out of scope** for this task.

---

## 6. Dependencies and authorization (`dependencies.py`)

- `HTTPBearer(auto_error=False)` so a missing header returns **401** with `WWW-Authenticate: Bearer` instead of 403.
- `CurrentUser`: a frozen dataclass or Pydantic model with `id`, `organization_id`, `role`.
- `get_current_user`: decode the token (any failure is 401). Load the user by primary key. If the user is missing or `is_active = false`: **401**. If the token's `org` or `role` differs from the database row: **401**. Return `CurrentUser`.
- `require_role(*roles)`: a dependency factory that returns **403** `"Insufficient permissions"` when the current role is not allowed. Provide `require_admin` and `require_learner` shortcuts.
- **Tenant rule for all future code:** `organization_id` for every tenant query comes only from `CurrentUser.organization_id`, never from a request body, query string or path. A resource from another organization returns **404**, not 403.

---

## 7. Other requirements

- **CORS:** `CORSMiddleware` with `allow_origins = CORS_ORIGINS`, `allow_credentials = True`, methods `GET, POST, OPTIONS`, headers `Authorization, Content-Type`.
- **Logging:** never log passwords, raw tokens, refresh cookies, token hashes or invitation links, including in exception messages and in `send_error`.
- **Error leakage:** unexpected errors return a generic 500 body with no stack trace.
- **Timing and enumeration:** follow the generic-error rules in 5.2, 5.7 and 5.8.

---

## 8. Required tests (pytest, real PostgreSQL test database, existing rollback fixtures, FastAPI `TestClient`, fake `EmailSender`)

Use a dedicated test database. Test routes that require roles can be registered only in the test app.

**Registration and login**
1. `register-organization` creates the organization and an admin, returns an access token, sets the refresh cookie with `HttpOnly`, and stores an Argon2id hash (starts with `$argon2id$`).
2. Registering an existing email in a different casing returns 409 and leaves no organization row behind.
3. Two organizations with the same name get different slugs.
4. Login succeeds and updates `last_login_at`. A wrong password, an unknown email and a deactivated user all return the **identical** 401 body.
5. More than `LOGIN_RATE_LIMIT` requests return 429.

**Tokens and guards**
6. `/auth/me` returns the user for a valid token. Missing header, expired, tampered, `alg: none`, wrong secret and wrong issuer tokens all return 401.
7. A valid token for a user who was deactivated afterwards returns 401.
8. A learner token on an admin-only route returns 403, and an admin token on a learner-only route returns 403.

**Refresh and logout**
9. Refresh rotates: the old row has `revoked_at` and `replaced_by_id`, a new row exists, the cookie value changes, and a new access token is returned.
10. Presenting an already-revoked refresh token returns 401 **and** every refresh token of that user is revoked afterwards (including the newest one), and this persists.
11. Unknown token, expired token and missing cookie each return 401. A deactivated user's refresh returns 401 and the token is revoked.
12. Logout revokes the token and clears the cookie, a second logout still returns 204, and refresh after logout returns 401.

**Invitations**
13. Creating an invitation stores a 64-character `token_hash`; the fake sender received a link whose token's SHA-256 equals that hash; `role` is `learner`; `expires_at` is about 7 days out; `organization_id` and `invited_by` come from the admin.
14. A learner calling `POST /invitations` gets 403, and an unauthenticated call gets 401.
15. Inviting an email that already has a user returns 409. Re-inviting a pending email revokes the old invitation and creates a new pending one.
16. When the email sender fails, the response is 502, the row exists with `send_error` set, and `resend` then succeeds and clears `send_error`.
17. `accept-invite` creates the user with organization, role and name from the invitation, creates `learner_profiles` with the job title, sets `used_at`, issues no tokens, and the learner can then log in.
18. Unknown, expired, used and revoked tokens return **identical** 400 bodies for both `invitation-info` and `accept-invite`.
19. A weak password returns 422 and the invitation can still be used afterwards.
20. A body that includes `organization_id`, `role` or `email` is rejected with 422 and creates nothing.
21. An admin of organization A cannot list organization B's invitations (they see only their own) and gets 404 when revoking or resending them.
22. During invitation creation and login, no log record (use `caplog`) contains the raw token, the password or the refresh cookie value.

The existing 18 schema tests must still pass.

---

## 9. Out of scope (README "Known gaps")

- Password change, password reset and forgotten-password flow.
- Email verification for the self-registering admin.
- Per-email login lockout and CAPTCHA. The rate limiter is per IP and per process only.
- Access-token blocklist (a logged-out access token works until it expires, up to 15 minutes).
- Multi-admin per company and admin invitations. MFA and SSO.
- Bulk CSV invitations.
- Grace window for concurrent refresh requests.

---

## 10. Definition of done

- All 22 new tests and the 18 existing schema tests pass.
- No schema change and no new migration; `alembic check` reports no drift.
- `.env.example` lists every new variable with placeholder values; no secret is committed.
- `README.md` gets an "Authentication" section: the token flow, cookie settings, role guards, the invitation flow, and the known gaps from section 9.
- Final report: files created or changed, how to run the tests, any deviation from this spec (with the reason), and any question left unresolved.

---

## 11. Build phases

1. **Foundations:** config, `security.py`, `EmailSender`, `CurrentUser`, `get_current_user`, `require_role`, CORS. Tests 6 to 8.
2. **Registration and login:** repositories, `register-organization`, `login`, `me`, rate limiting. Tests 1 to 5.
3. **Refresh and logout:** rotation, reuse detection, logout. Tests 9 to 12.
4. **Invitations:** create, list, revoke, resend, `invitation-info`, `accept-invite`. Tests 13 to 21.
5. **Hardening:** log checks (test 22), `.env.example`, README, final report.
