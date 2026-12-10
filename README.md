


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

## Background jobs

Celery provides separate worker pools for email delivery and maintenance jobs, while Redis serves as the broker so web requests can enqueue work without running it inline. No email, summary, or drop-detection task is implemented yet.

Set `REDIS_URL` in `backend/.env` for local development. To start the Redis broker, the email and maintenance workers, and the single beat scheduler:

```bash
docker compose up -d redis worker-emails worker-maintenance beat
```

Compose reads the workers' application settings from `backend/.env`, points Redis at the `redis` service, and rewrites the database hostname to `host.docker.internal` while preserving the configured credentials. Keep PostgreSQL reachable from the host on its configured port.

Check service health and logs:

```bash
docker compose ps
docker compose logs -f worker-emails worker-maintenance beat
```

The maintenance worker can be smoke-tested by dispatching the ping task; it logs a line when consumed:

```bash
docker compose exec worker-maintenance celery -A backend.jobs.celery_app:celery_app call backend.jobs.maintenance.ping
```

Stop the services with `docker compose down`. Redis data remains in its named volume. Future tasks should open their own database session and accept only record IDs as arguments. Task names under `backend.jobs.emails.*` route to `emails`; names under `backend.jobs.maintenance.*` route to `maintenance`.

## Course management

### Admin flow
1. Create a `draft` course via `POST /courses`.
2. Add video-based modules via `POST /courses/{course_id}/modules` (including `title`, `description`, `video_url`, `difficulty`, `skill_tag`, optional `duration_minutes`, and optional `transcript`). Modules can be reordered (`PUT /courses/{course_id}/modules/order`) or soft-archived (`DELETE /courses/{course_id}/modules/{module_id}`).
3. Create or generate assessments:
   - **Module quizzes:** `POST /courses/{course_id}/modules/{module_id}/quiz` (empty draft) or `.../quiz/generate` (LLM-generated draft).
   - **Onboarding assessment:** `POST /courses/{course_id}/onboarding-assessment` (empty draft) or `.../onboarding-assessment/generate` (LLM-generated draft covering all distinct non-archived module `skill_tag`s).
4. Review and edit `draft` assessments and questions (`GET/PATCH /assessments/{id}`, `POST /assessments/{id}/questions`, `PATCH/DELETE /questions/{id}`), then publish each assessment (`POST /assessments/{id}/publish`).
5. Publish the course via `POST /courses/{course_id}/publish`. A course can be published only when it has at least one non-archived module, a `published` onboarding assessment with at least one question, and at least one onboarding question for every distinct module `skill_tag`.

### Published assessment rules
- Published assessments cannot be regenerated, edited, or have questions added, modified, or deleted (`409`).
- To change a published assessment, unpublish it first (`POST /assessments/{id}/unpublish`). Unpublishing is blocked (`409`) once any learner `assessment_attempts` exist for it so historical scores stay consistent.

### Configuring the LLM key and model
Set these in `backend/.env` (or environment variables):
- `LLM_PROVIDER=gemini` (or `fake` for local testing without an API key)
- `LLM_API_KEY=<your Google AI Studio API key>`
- `LLM_MODEL=<model name, e.g. gemini-2.5-flash>`

If `LLM_API_KEY` or `LLM_MODEL` is not set, the application still starts normally and generate endpoints return `503` (`"AI generation is not configured"`).

### Retry, backoff, and circuit-breaker behavior
- **Transient provider errors (`429` and `5xx`):** `GeminiClient` automatically retries with exponential backoff plus random jitter, honoring any `Retry-After` header sent by the provider, without sleeping past `LLM_BACKOFF_MAX_TOTAL_SECONDS` (default 20s). Timeouts and non-`429` `4xx` errors are not retried.
- **Invalid LLM output:** If the model returns malformed JSON or fails validation (e.g., wrong option count or unknown `skill_tag`), the generator retries up to `LLM_MAX_RETRIES` times (default 1). If it still fails, nothing is saved and the endpoint returns `502`.
- **Circuit breaker:** After `CIRCUIT_BREAKER_FAILURE_THRESHOLD` (default 5) consecutive provider failures, the in-memory circuit breaker opens for `CIRCUIT_BREAKER_COOLDOWN_SECONDS` (default 60s) and immediately returns `503` without calling the provider. After the cooldown, it allows one trial call; if that succeeds, normal traffic resumes. Invalid-output failures do not trip the breaker.

### Known gaps (MVP)
- Video upload and hosting (URL only); no automatic duration detection.
- Multiple-choice questions only (no short-answer questions).
- No sections or chapters above modules.
- Editing questions of a published assessment requires unpublishing first, which is blocked once attempts exist.
- No automatic handling for learners who already have a path when modules are added, archived, or reordered later.
- Learner-facing endpoints, path generation, emails, analytics, and frontend are out of scope for this module.
- Free LLM tiers have daily and per-minute limits; generate endpoints return clear `429`/`502`/`503` errors and every assessment can be written by hand.

### Next steps
- Async generation jobs (background queue) for large courses.
- Shared/distributed rate limiter (e.g., Redis-backed) across multiple API workers.
- Multi-provider LLM fallback when the primary provider is unavailable.
- Per-organization LLM usage quotas and metering.

## Learner flow

Learners receive accounts via the invitation flow (see Authentication above). Once logged in with a `learner` role token they can browse, enroll, and take the onboarding assessment.

### Browse and enroll
- `GET /learner/courses` — Paginated list of published courses of the learner's organization (`page`, `page_size`). Each item includes `module_count` (non-archived modules only), `enrollment_status` and `enrollment_id` for the learner's own enrollment.
- `GET /learner/courses/{course_id}` — Full course detail including non-archived modules ordered by `order_index`. Module fields: `id`, `title`, `description`, `difficulty`, `skill_tag`, `duration_minutes`. Video URLs and transcripts are withheld until a path is generated (Part B). Returns 404 for draft, archived, or other-organization courses.
- `POST /learner/courses/{course_id}/enroll` — No body. Creates an enrollment with `status = 'assessment_pending'`. Returns 404 if the course is not published and in the learner's organization. Returns 409 if already enrolled (duplicate-key race is also caught as 409). Returns `201` with `{id, course_id, status, enrolled_at}`.

### My enrollments
- `GET /learner/enrollments` — Paginated list of the learner's own enrollments with `onboarding_submitted` flag.
- `GET /learner/enrollments/{enrollment_id}` — Enrollment detail including `onboarding_result` (the result object, or `null` if not yet submitted).

### Taking the onboarding assessment
- `GET /learner/enrollments/{enrollment_id}/onboarding-assessment` — Returns `{assessment_id, title, questions: [{id, question_text, options: [{key, text}]}]}`. Questions are ordered by id. `correct_option`, `skill_tag`, and `points` are **never** returned. Returns 409 if the course is no longer published, the assessment is not published, or the learner has already submitted.
- `POST /learner/enrollments/{enrollment_id}/onboarding-assessment/submit` — Body: `{"answers": [{"question_id": int, "selected_option": string|null}]}`. Every question must have exactly one answer; `selected_option` may be `null` (skipped, treated as incorrect). Scores are computed server-side. Returns 201 with the result object on success; 409 if already submitted; 422 for invalid answers (missing, duplicate, foreign, or invalid option key).

### Result
- `GET /learner/enrollments/{enrollment_id}/onboarding-result` — Returns `{attempt_id, assessment_id, total_score, skill_scores, submitted_at}` where `skill_scores` maps every skill tag that appears in the assessment to an integer 0–100. Returns 404 if the learner has not submitted yet.

### Rules
- The onboarding assessment can be taken **exactly once** per enrollment (`attempt_number = 1`). Retakes are not supported.
- `correct_option`, per-question correctness, `skill_tag` and `points` on questions are never sent to learners.
- The enrollment status stays `assessment_pending` after submitting the assessment. It becomes `active` only when a learning path is generated (Part B, out of scope here).
- Scores use **half-up rounding** (12.5 → 13) computed with integers, not Python `round()`.
- `organization_id` and `user_id` are taken from the JWT only — never from request bodies.

### Known gaps (Learner MVP)
- **Retaking the onboarding assessment.** The schema supports `attempt_number`, but there is no endpoint.
- **Module quizzes for learners, module completion, progress events and the progress bar (Part C).**
- **Un-enrolling, the `dropped` status and the drop-detection job.**
- **Handling module changes after enrollment.** No policy is defined for learners who already have a path when modules are added, archived, or reordered later.
- **Admin can unpublish an onboarding assessment** of a published course while no attempts exist. Learners then get 409 until it is re-published.
- **No frontend.**

## Learning path

After submitting the onboarding assessment a learner generates a personalized learning path. The path sequences non-archived modules based on their skill-tag scores and may skip modules whose skill-tag score meets the skip threshold.

### Generating a path
- `POST /learner/enrollments/{enrollment_id}/path/generate` — Generates the path for an enrollment whose onboarding assessment has been submitted. Returns `201` with the path on success. The enrollment's status moves from `assessment_pending` to `active`.
  - `409` if the enrollment is not in `assessment_pending` status, an assessment attempt has not been submitted, or a path already exists.
  - `503` if the LLM is not configured or its circuit breaker is open.
  - `502` if the LLM returned an invalid response after retries. In both LLM-failure cases a **fallback path** is generated instead (all non-archived modules in `order_index` order, `fallback_used: true`).

### Reading the path
- `GET /learner/enrollments/{enrollment_id}/path` — Returns the active learning path with its items, sorted placed-first (ascending position) then skipped-last. Each item includes `title`, `description`, `difficulty`, `skill_tag`, `duration_minutes`, and `video_url` (available once a path exists). Returns `404` if no active path exists.

### Regenerating a path
- `POST /learner/enrollments/{enrollment_id}/path/regenerate` — Requests a new personalized path for an enrollment whose current path was generated with `fallback_used: true`. Deactivates the old path and writes a new one atomically. Returns `201` with the new path.
  - `409` if no active path exists, the active path is already personalized (`fallback_used: false`), the enrollment is not `active`, or the regeneration cap has been reached.
  - `503` / `502` on LLM failure. On failure **nothing is saved** — the original fallback path remains active.
  - Rate-limited per user (`PATH_REGENERATE_RATE_LIMIT`, default `1/10 minutes;5/day`). Exceeding the limit returns `429` with a `Retry-After` header.
  - Maximum `PATH_MAX_REGENERATIONS` (default `3`) regenerations per enrollment.

### Path response fields
| Field | Description |
|---|---|
| `path_id` | Unique identifier for this path version |
| `enrollment_id` | The enrollment this path belongs to |
| `fallback_used` | `true` if the LLM was unavailable and a fallback ordering was used |
| `created_at` | When this path was saved |
| `items` | Ordered list of path items (placed first, then skipped) |

Each item in `items`:

| Field | Description |
|---|---|
| `module_id` | Module identifier |
| `position` | 1-based position in the sequence, `null` for skipped modules |
| `is_skipped` | `true` if the learner's skill score met the skip threshold |
| `reason` | LLM-generated rationale (or `null` for fallback paths) |
| `title`, `description`, `difficulty`, `skill_tag`, `duration_minutes`, `video_url` | Module metadata |

### Path-related config
| Variable | Default | Description |
|---|---|---|
| `PATH_SKIP_SCORE_THRESHOLD` | `80` | Minimum skill-tag score (0–100) for a module to be skipped |
| `PATH_MAX_REGENERATIONS` | `3` | Maximum regenerations per enrollment |
| `PATH_REGENERATE_RATE_LIMIT` | `1/10 minutes;5/day` | Rate limit for the regenerate endpoint, per user |

## Progress tracking

### Flow
- `GET /learner/enrollments/{enrollment_id}/progress` — Returns the learner's progress summary (`status`, `completion_percent`, `completed_count`, `total_count`, `next_module_id`, `last_activity_at`, and non-skipped `items` ordered by `position`). Uses a constant number of queries regardless of module count. Returns `404` if the enrollment is not the learner's or has no active path.
- `POST /learner/enrollments/{enrollment_id}/modules/{module_id}/start` — Records a `started` event (`ON CONFLICT DO NOTHING`) and updates `last_activity_at`. Returns `200` with the updated progress summary.
- `POST /learner/enrollments/{enrollment_id}/modules/{module_id}/complete` — Records `started` (if missing) and `completed` events (`ON CONFLICT DO NOTHING`), enforces the module quiz gate, and sets the enrollment to `completed` with `completed_at` when every non-skipped item in the active path is completed.
- `GET /learner/enrollments/{enrollment_id}/modules/{module_id}/quiz` — Returns the module's published quiz (`quiz_id`, `title`, `pass_percent`, `attempts_count`, and ordered `questions` without `correct_option`, `skill_tag`, or `points`). Returns `404` if no published quiz exists.
- `POST /learner/enrollments/{enrollment_id}/modules/{module_id}/quiz/submit` — Validates one answer per question, scores with half-up integer rounding via `scoring.py`, stores the attempt (`attempt_number` increments on unlimited retakes) and `attempt_answers`, updates `last_activity_at`, and returns `201` with `{attempt_id, attempt_number, total_score, passed, pass_percent}`. Does not auto-complete the module.
- `GET /learner/enrollments` and `GET /learner/enrollments/{enrollment_id}` also include `completion_percent` (`int`, or `null` when there is no active path), computed via grouped queries without N+1.

### Completion rules, quiz gate, and idempotency
- **No sequencing lock:** Learners can start and complete non-skipped modules in any order; `next_module_id` points to the first incomplete item by `position`.
- **Quiz gate:** If a module has a `published` `module_quiz` with `pass_percent` not `null`, `complete` requires at least one passing attempt (`passed = true`); otherwise it returns `409` (`"Pass the module quiz first"`). A draft quiz, no quiz, or a quiz with `pass_percent = null` does not gate completion.
- **Idempotency & regeneration:** `progress_events` is append-only (`ON CONFLICT DO NOTHING` on `(enrollment_id, module_id, event_type)`), preserving the first `occurred_at`. Events belong to `(enrollment_id, module_id)` rather than a path, so progress survives path regeneration.
- **Reactivation & completed lock:** Any write action (`start`, `complete`, `quiz/submit`) on a `dropped` enrollment reactivates it to `active` and clears `dropped_at` and `dropped_module_id`. Writes on a `completed` enrollment return `409` (`"Course already completed"`).
- **Polling:** The progress endpoint is designed to be polled by the frontend (~every 10s) with a constant query count.

### Known gaps (Progress tracking MVP)
- No admin analytics, at-risk learners, or drop-off module reports (Part E).
- No daily drop-detection job or emails, including course-completion emails (Part D). Only reactivation on learner action is implemented here.
- No locking of modules until earlier ones are completed.
- No retake limits or cooldowns for module quizzes, and no per-question wrong-answer feedback.
- No tracking of video playback or time spent.
- No quizzes for skipped modules.
- No real-time push (SSE); the frontend polls `GET /progress`.
- No frontend.

### Welcome email
An `email_logs` row (type `welcome`) is inserted the first time a path is generated for an enrollment. If the email sender is not configured the row is still written, allowing a background job to retry later.
