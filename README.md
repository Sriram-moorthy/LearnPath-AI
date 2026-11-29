


## Authentication

### Token flow
- `POST /auth/register-organization` creates the organization and first admin user in one transaction, returns an access token in the JSON body, and sets an opaque refresh token in an HttpOnly cookie.
- `POST /auth/login` authenticates by email/password, returns an access token in the JSON body, and sets a refresh cookie. Failed login, unknown email, and deactivated-user cases return the same `401` body.
- `POST /auth/refresh` reads the refresh cookie only, rotates the refresh token, and returns a new access token + new refresh cookie. Reusing a revoked refresh token revokes all of that user's refresh tokens and returns `401`.
- `POST /auth/logout` revokes the presented refresh token if present and always clears the refresh cookie. It is idempotent and does not require a valid access token.
- `GET /auth/me` returns the current authenticated user.

Access tokens are JWTs (`HS256`) with claims `sub`, `org`, `role`, `iat`, `exp`, `iss`. They are short-lived (default 15 minutes) and are kept in frontend memory. Refresh tokens are opaque random strings; only their SHA-256 hash is stored in `refresh_tokens`.

### Cookie settings
Refresh cookies are set with `HttpOnly`, `Secure` (configurable), `SameSite` (configurable, default `lax`), `Path` (default `/auth`), and optional `Domain`. `COOKIE_SECURE=false` should be used only for local HTTP development. `REFRESH_COOKIE_PATH` must match the browser-visible API path.

### Role guards
- `get_current_user` decodes the JWT, loads the user by primary key, rejects missing/inactive users, and rejects token claim mismatches against the database row.
- `require_role(...)` returns `403` for authenticated users without the required role.
- `organization_id` for tenant-scoped queries comes from the authenticated user, not request bodies. Cross-tenant resources should return `404`.

### Invitation flow
- Admins create learner invitations via `POST /invitations`. The raw invitation token is emailed after commit and never stored; only its SHA-256 hash is stored.
- `POST /auth/invitation-info` accepts the raw token in the request body and returns display information for valid invitations.
- `POST /auth/accept-invite` validates the token, creates the learner user and learner profile in one transaction, marks the invitation used, and returns `201` with no auth tokens. The learner then logs in normally.
- Invitation management endpoints (`GET /invitations`, `POST /invitations/{id}/revoke`, `POST /invitations/{id}/resend`) are admin-only and organization-scoped.

### Known gaps (MVP)
- No password change, password reset, or forgotten-password flow.
- No email verification for the self-registering admin.
- No per-email login lockout or CAPTCHA; login rate limiting is per IP and per process only.
- No access-token blocklist; a logged-out access token remains valid until expiry (up to 15 minutes).
- No multi-admin/company admin invitations, MFA, or SSO.
- No bulk CSV invitations.
- No grace window for concurrent refresh requests; two simultaneous refreshes can trigger reuse detection and log the user out.
