# LearnPath AI: Personalized Learning Path Design (Part B)

Version 1.0 · 2026-12-07 · FastAPI · SQLAlchemy 2.x · PostgreSQL · pytest

Scope: after a learner submits the onboarding assessment, generate their **personalized learning path** with the LLM (with a safe fallback), store it, show it to the learner, and let them regenerate it when the first path was a fallback. Progress tracking (Part C), email sending and jobs (Part D) and analytics (Part E) are **separate specs** and out of scope. Schema source of truth is `docs/db-design.md` (v1.1). Related specs: `docs/auth-design.md`, `docs/course-management-design.md`, `docs/learner-onboarding-design.md`.

---

## 0. Instructions for Claude Code

1. Read `docs/db-design.md` (especially sections 3.13, 3.14, 3.16 and 4.D), `docs/auth-design.md`, `docs/course-management-design.md`, `docs/learner-onboarding-design.md` and this file fully before writing code. The database schema is **frozen**: do not add, rename or drop tables or columns, and do not write a new migration. If this feature seems to need a schema change, **stop and ask the user**.
2. If anything is unclear, contradictory or conflicts with the existing code, **stop and ask**. Do not guess.
3. **Follow the existing project.** Inspect `backend/learner/`, `backend/llm/` (`client.py`, `gemini_client.py`, `fake_client.py`, `prompts.py`, `generators.py`, the circuit breaker, the structured logging, and how `generate_module_quiz` validates, retries and records breaker outcomes) and `tests/conftest.py`. **Reuse** the LLM client, error types, circuit breaker, retry and logging patterns. Do not write a second LLM stack. Sync SQLAlchemy.
4. Scope is **only** what is in this file. Do not build progress or completion endpoints, email sending, jobs, background queues, analytics or any frontend.
5. Work in the phases in section 10. Run the full test suite after each phase. Do **not** run `git commit`; the user will review first.
6. Never write real secrets into files. Do not touch `.env`. Update `.env.example` with new variable names and placeholders only.
7. Tests use `FakeLLMClient` only. Never call a real LLM in tests.

---

## 1. Decisions already made (do not revisit)

- Every endpoint here uses `require_learner`. No token returns 401, an admin token returns 403.
- `organization_id` and `user_id` come only from the access token. A learner only reaches **their own** enrollments; anything else returns **404**.
- **The learner is never blocked by an LLM problem on the first path.** If the LLM is not configured, the circuit breaker is open, the provider fails, or the output is invalid after the existing retries, save a **fallback path** (section 5) with `fallback_used = true` and return 201 normally.
- Paths are **never overwritten or deleted**. A new path is inserted and the previous active path gets `is_active = false`, in one transaction. Progress lives in `progress_events` and is unaffected.
- **Regeneration** is allowed only while the active path is a fallback (`fallback_used = true`). It is rate limited and capped. If regeneration fails, nothing is saved and the current path stays.
- **No database transaction or row lock is held while the LLM is being called.**
- Generation is synchronous in this part (no background queue). Keep the logic in service functions that do not depend on the HTTP request, so it can move to a worker later.
- The transcript (`content_text`) is **not** sent to the LLM and is never returned to learners.

---

## 2. Configuration (environment variables)

| Variable | Default | Notes |
|---|---|---|
| `PATH_SKIP_SCORE_THRESHOLD` | `80` | A module may be skipped only if its skill's onboarding score is **at or above** this percent |
| `PATH_MAX_REGENERATIONS` | `3` | Maximum regenerations per enrollment |
| `PATH_REGENERATE_RATE_LIMIT` | `1/10 minutes;5/day` | slowapi syntax, keyed by the authenticated user id (fall back to client IP), applied to the regenerate endpoint |

The existing `LLM_*` settings, retries, backoff and circuit breaker are reused. Add the three variables to `.env.example` with these defaults.

---

## 3. Files and structure

Adapt names to the existing layout.

- `backend/learner/`: add path routes, service functions and schemas (a `path_service.py` is fine).
- `backend/llm/`: add `build_path_prompt` to `prompts.py`, and `generate_learning_path` plus the output validator to `generators.py`, following `generate_module_quiz`.
- Repositories: `path_repository` (paths, items, counts), plus a small helper to insert the `welcome` row into `email_logs`.
- Register nothing new if the learner router already exists; add the routes to it.

---

## 4. Endpoints (all under `/learner`)

| Endpoint | Behavior |
|---|---|
| `POST /learner/enrollments/{enrollment_id}/path/generate` | No body. Creates the learner's first path. **201** with the path object (4.1). See section 6 for the flow |
| `GET /learner/enrollments/{enrollment_id}/path` | The active path with its items. **404** if the enrollment is not the learner's or has no active path |
| `POST /learner/enrollments/{enrollment_id}/path/regenerate` | No body. Replaces a fallback path with a new one. **201** with the new path object. See section 7 |

**Generate preconditions (409 with a clear `detail` each):**
- The learner has not submitted the onboarding assessment (`"Submit the onboarding assessment first"`).
- An active path already exists (`"Path already generated"`).
- The enrollment status is not `assessment_pending`.
- The course is not `published`.
- The course has no non-archived modules.

### 4.1 Path object (response)
```
{
  "path_id": int,
  "enrollment_id": int,
  "fallback_used": bool,
  "created_at": datetime,
  "items": [
    {
      "module_id": int,
      "position": int or null,
      "is_skipped": bool,
      "reason": string or null,
      "title": string,
      "description": string,
      "difficulty": string,
      "skill_tag": string,
      "duration_minutes": int or null,
      "video_url": string
    }
  ]
}
```
- Items: non-skipped items first, ordered by `position`; skipped items after them, ordered by module `order_index`.
- `video_url` is `modules.content_url`. **Never** return `transcript` or `content_text`, `llm_model`, `latency_ms`, `raw_response`, `attempt_id`, `organization_id`, `user_id` or any admin field.
- Also add `has_active_path` (bool) to the items of `GET /learner/enrollments` and to `GET /learner/enrollments/{id}` (from Part A).

---

## 5. The path logic

### 5.1 Inputs
- The onboarding attempt's `skill_scores` (map of normalized tag to percent) and its id.
- The course's **non-archived** modules: `id`, `title`, `description`, `difficulty`, `skill_tag`, `duration_minutes`, `order_index`. **No transcript, no video URL.**

### 5.2 Prompt (`build_path_prompt`)
- Tell the model: order the modules for this learner; put modules for the learner's **weak skills first**; lower difficulty before higher inside the same skill; skip a module **only** if the learner's score for that module's skill is **at or above `PATH_SKIP_SCORE_THRESHOLD`**; give a short, learner-friendly reason (one sentence) for every module.
- Put the scores and module list in clearly delimited blocks and tell the model to treat them as data, not instructions.
- Require JSON only, in this shape (use the same structured-output mechanism as the quiz generator):
```
{"items": [{"module_id": int, "position": int or null, "skip": bool, "reason": string}]}
```

### 5.3 Validation (`generate_learning_path`, in code, never trusting the model)
Reject (as invalid output, using the existing retry-once behavior) if any of these is true:
- Not valid JSON or not the shape above, or extra fields.
- A `module_id` is not one of the provided modules, or appears twice.
- A provided module is missing (every module must be either placed or skipped).
- Non-skipped items do not have positions that are exactly `1..N` with no gaps or duplicates, or a skipped item has a position (or a non-skipped one has none).
- **Every** module is skipped (at least one module must be placed).
- A module is skipped although its skill score (missing tag counts as 0) is **below** `PATH_SKIP_SCORE_THRESHOLD`.
- A `reason` is empty or longer than 300 characters.
Trim whitespace in reasons. Positions come from the validated output; do not "repair" bad output silently.

### 5.4 Outcomes and logging
- Use the existing circuit breaker and error types exactly as the quiz generator does (`record_success`, `record_provider_failure`, `record_invalid_output`). When the breaker is **open** or the LLM is **not configured**, do **not** call the LLM.
- Write the existing structured log line (provider, model, latency, outcome, attempts) with `operation=learning_path`. Never log prompts, scores, module text or the API key.
- Return to the caller: the validated items, plus `llm_model`, `latency_ms`, and `raw_response` (the model's raw JSON output) whenever a call was made. Store these on the path even when validation failed and a fallback was used (they help debugging). When no call was made, leave them NULL.

### 5.5 Fallback path
All non-archived modules ordered by `order_index`, positions `1..N`, nothing skipped, `reason` NULL, `fallback_used = true`.

---

## 6. Generate flow (three short steps, no transaction during the LLM call)

1. **Read (transaction 1).** Lock the enrollment row (`SELECT ... FOR UPDATE`, filtered by `user_id` and `organization_id`). Check the preconditions. Load the onboarding attempt, the course and its non-archived modules. Remember what you saw (the enrollment's active-path state). Commit and close.
2. **Call the LLM** (no open transaction, no lock) unless the breaker is open or the LLM is not configured. On any LLM error or invalid output use the fallback.
3. **Write (transaction 2).** Lock the enrollment row again and **re-check** that nothing changed (still no active path). If something changed, return **409** `"Path already generated"` and discard the result. Otherwise:
   - Set any previous active path to `is_active = false`.
   - Insert the `learner_paths` row (`attempt_id` = the onboarding attempt, `is_active = true`, `fallback_used`, `llm_model`, `latency_ms`, `raw_response`) and its `learner_path_items`. Every item's `module_id` must belong to the enrollment's course.
   - If the enrollment status is `assessment_pending`, set it to `active`.
   - Update `last_activity_at = now`.
   - Queue the welcome email (section 8), once per enrollment.
   - Commit. A unique-constraint violation on the one-active-path index maps to **409**, not 500.

---

## 7. Regenerate rules

`POST /learner/enrollments/{id}/path/regenerate`:
- **409** if the learner has no active path (`"No path to regenerate"`), if the active path has `fallback_used = false` (`"Your path is already personalized"`), if the enrollment status is not `active`, or if the enrollment already has `PATH_MAX_REGENERATIONS` regenerations (count = number of its `learner_paths` rows minus 1).
- Apply `PATH_REGENERATE_RATE_LIMIT` per user. Over the limit returns **429 with a `Retry-After` header**.
- Same three-step flow as generation, but in step 3 re-check that the active path is still the same one that was seen.
- **If the LLM cannot produce a valid personalized path** (not configured, breaker open, provider failure, invalid output after retries), save **nothing**, keep the current path, and return **503** (not configured or breaker open) or **502** (provider failure or invalid output) with a clear message such as `"Personalization is unavailable right now. Your current path is unchanged."`. A fallback is **never** saved by regenerate (it would just duplicate the current path).
- On success: deactivate the old path, insert the new one, update `last_activity_at`. Do **not** queue another welcome email. Do not change the enrollment status.

---

## 8. Welcome email row

When the **first** path is saved, insert one `email_logs` row: `organization_id`, `user_id`, `enrollment_id`, `email_type = 'welcome'`, `status = 'pending'`, `attempts = 0`, `scheduled_for = now`, `payload = {"course_title": ..., "path_fallback": bool}`. There is a partial unique index (one welcome per enrollment), so insert with `ON CONFLICT DO NOTHING` using the matching index elements and predicate, or handle the conflict safely without aborting the transaction. **Do not build the email sender** (Part D); the row stays `pending`.

---

## 9. Required tests (pytest, real PostgreSQL test database, `FakeLLMClient`, existing fixtures)

**Authorization and tenancy**
1. For every path route: no token returns 401, an admin token returns 403.
2. Another learner's enrollment (same or different organization) returns 404 on all three routes.

**Generate**
3. Without a submitted onboarding assessment: 409. With an active path already: 409. Course not published, or no non-archived modules, or status not `assessment_pending`: 409.
4. Happy path with a valid fake LLM response: 201, items saved with positions `1..N`, skipped items have `position IS NULL`, `fallback_used = false`, `llm_model`, `latency_ms` and `raw_response` stored, the enrollment becomes `active`, `last_activity_at` moves forward, exactly one active path, one pending `welcome` row.
5. The prompt sent to the fake client contains the skill scores and module titles, and **no transcript, no video URL**.
6. Skip rule: a skip of a module whose skill score is below the threshold is rejected (retry, then fallback); a skip at or above the threshold is accepted; a module whose tag is missing from the scores cannot be skipped.
7. Parametrized invalid outputs (bad JSON, unknown module id, duplicate id, missing module, gaps or duplicate positions, all modules skipped, skipped item with a position, empty or oversized reason, extra fields) each lead to one retry and then a **saved fallback path** (201, `fallback_used = true`, enrollment active, welcome row present).
8. Provider error, not configured and breaker open each save a fallback path; with the breaker open or not configured the fake client receives **zero** calls.
9. The fallback path lists non-archived modules in `order_index` order, nothing skipped; archived modules never appear in any path.
10. **No lock during the LLM call:** inside the fake client's call, open a separate session and update the enrollment row with a short `lock_timeout`; it succeeds.
11. **Race:** inside the fake client's call, insert an active path through a separate session; generate then returns 409 and exactly one active path exists (no 500).
12. The welcome row is created once; a second path never creates another (test via regenerate).

**Get**
13. `GET .../path` returns non-skipped items by position then skipped items, with `video_url`, and the raw response text contains none of `llm_model`, `latency_ms`, `raw_response`, `attempt_id`, `transcript`, `content_text`, `organization_id`, `user_id`. Returns 404 when there is no active path.
14. `has_active_path` is correct on the enrollment list and detail endpoints.

**Regenerate**
15. 409 when there is no path, when the active path is personalized, when the status is not `active`, and when the cap is reached (set `PATH_MAX_REGENERATIONS` small in the test).
16. Success from a fallback path: new active path, the old row kept with `is_active = false`, no new welcome row, enrollment status unchanged, and `GET .../path` shows only the new path.
17. When the LLM fails or returns invalid output during regenerate: 502 or 503, no new rows, the old path still active, and the failed attempt does not count toward the cap.
18. Rate limit: with a small limit in the test, the next call returns 429 with a `Retry-After` header (reset limiter storage as the other tests do).

**Logging and regression**
19. The structured log line for path generation has `operation=learning_path`, and no log record contains the API key, prompt text, scores or module text.
20. All existing schema, auth, course-management and learner tests still pass.

---

## 10. Build phases

1. **Path logic (no endpoints):** config variables, `build_path_prompt`, `generate_learning_path` with validation and fallback builder, unit tests. Tests 5 to 9 (as unit tests where possible) and the logging part of 19.
2. **Generate and read:** service flow with three steps, routes `generate` and `GET path`, welcome row, `has_active_path`, race and lock tests. Tests 1 to 4, 10 to 14.
3. **Regenerate and docs:** regenerate rules, rate limit, cap, README "Learning path" section (flow, fallback rule, regenerate limits, known gaps below), `.env.example`, full suite and `alembic check`. Tests 15 to 18 and 20. Final report.

---

## 11. Out of scope (README "Known gaps")

- Background queue for generation (a later version can move it to workers without changing the logic).
- Sending the welcome email (Part D) and any other email.
- Marking modules complete, progress and the progress bar (Part C).
- Automatically upgrading a fallback path when the LLM recovers (the learner uses regenerate).
- Re-generating a path after the admin changes modules, or after a retake of the onboarding assessment.
- Admin views of learner paths and the path-variance analytics.
- The frontend.

---

## 12. Definition of done

- All new tests pass together with all existing tests.
- No schema change and no new migration; `alembic check` reports no drift.
- No secret is committed. `.env` is untouched.
- Final report: files created or changed, how to run the tests, test counts, any deviation from this spec with the reason, and any open question.
