# LearnPath AI: Progress Tracking Design (Part C)

Version 1.0 · 2026-12-08 · FastAPI · SQLAlchemy 2.x · PostgreSQL · pytest

Scope: after a learner has a path, let them **start** and **complete** modules, take **module quizzes**, and see their **progress** (completion percent for the progress bar, next module, per-module status). Completing every module completes the enrollment. Emails and jobs (Part D) and admin analytics (Part E) are **separate specs** and out of scope. Schema source of truth is `docs/db-design.md` (v1.1), especially sections 3.10 to 3.15 and 4.E to 4.F. Related specs: `docs/auth-design.md`, `docs/course-management-design.md`, `docs/learner-onboarding-design.md`, `docs/learning-path-design.md`.

---

## 0. Instructions for Claude Code

1. Read `docs/db-design.md` (sections 3.10 to 3.15, 4.A, 4.E, 4.F, 4.H), `docs/auth-design.md`, `docs/course-management-design.md`, `docs/learner-onboarding-design.md`, `docs/learning-path-design.md` and this file fully before writing code. The database schema is **frozen**: do not add, rename or drop tables or columns, and do not write a new migration. If this feature seems to need a schema change, **stop and ask the user**.
2. If anything is unclear, contradictory or conflicts with the existing code, **stop and ask**. Do not guess.
3. **Follow the existing project.** Inspect `backend/learner/` (the router, services, `scoring.py`, the enrollment locking and the 409 patterns used for the onboarding submit), the repositories and `tests/conftest.py`. **Reuse** `scoring.py` and the submit validation approach from the onboarding assessment. Sync SQLAlchemy. No LLM is used in this part.
4. Scope is **only** what is in this file. Do not build emails, jobs, the drop-detection job, admin analytics, certificates or any frontend.
5. Work in the phases in section 9. Run the full test suite after each phase. Do **not** run `git commit`; the user will review first.
6. Never write real secrets into files. Do not touch `.env`. No new configuration variables are needed.

---

## 1. Decisions already made (do not revisit)

- Every endpoint here uses `require_learner`. No token returns 401, an admin token returns 403.
- `organization_id` and `user_id` come only from the access token. A learner only reaches **their own** enrollments; anything else returns **404**.
- A module is a valid target only if it is in the enrollment's **active path** and **not skipped**. A module that is not in that path (including modules of other courses) returns **404**. A skipped module returns **409** (`"This module is skipped in your path"`).
- `progress_events` is **append-only**: never update or delete a row. Insert with `ON CONFLICT DO NOTHING` (unique on enrollment, module, event type), so repeating an action is **idempotent** and keeps the first `occurred_at`.
- **No sequencing lock.** Learners may start and complete modules in any order. The path order is a recommendation.
- Module quizzes may be **retaken without a limit**. Every attempt is stored (`attempt_number` increments).
- Correct answers and per-question correctness are **never** returned to learners.
- Completion percent uses the **active path's non-skipped items** only, and a module counts as completed by its `completed` event.
- Events belong to the enrollment and module, not to a path. A regenerated path keeps all earlier progress.

---

## 2. Files and structure

Adapt names to the existing layout.

- `backend/learner/`: add progress and quiz routes, service functions and schemas (`progress_service.py`, `quiz_service.py`, or similar). Reuse `scoring.py`.
- Repositories: `progress_repository` (events, progress summary queries) and reuse the attempt repository from Part A for quiz attempts.
- One helper used by every write action (start, complete, quiz submit): `touch_enrollment_activity(enrollment)` (section 4.4).

---

## 3. Endpoints (all under `/learner/enrollments/{enrollment_id}`)

| Endpoint | Behavior |
|---|---|
| `GET /progress` | The progress summary (3.1). **404** if the enrollment is not the learner's, or it has no active path |
| `POST /modules/{module_id}/start` | No body. Records a `started` event. **200** with the progress summary |
| `POST /modules/{module_id}/complete` | No body. Records a `completed` event if the rules in 4.2 allow it. **200** with the progress summary |
| `GET /modules/{module_id}/quiz` | The module's published quiz for the learner to answer (3.2) |
| `POST /modules/{module_id}/quiz/submit` | Body `{"answers": [...]}` as in the onboarding submit. **201** with the attempt result (3.3) |

Also add `completion_percent` (int or `null` when there is no active path) to the items of `GET /learner/enrollments` (computed with grouped queries, no N+1), and to `GET /learner/enrollments/{id}`.

**Preconditions for start, complete and quiz submit (409 with a clear `detail`):**
- No active path: `"Generate your path first"`.
- Enrollment status is `completed`: `"Course already completed"`.
- Module is skipped (see section 1).
Allowed enrollment statuses for writes: `active` and `dropped` (a dropped learner coming back is reactivated, section 4.4). `assessment_pending` has no path, so it returns the "Generate your path first" 409.

### 3.1 Progress summary (response of GET progress, start and complete)
```
{
  "enrollment_id": int,
  "status": "active" | "completed" | "dropped",
  "completion_percent": int,
  "completed_count": int,
  "total_count": int,
  "next_module_id": int or null,
  "last_activity_at": datetime,
  "items": [
    {
      "module_id": int,
      "position": int,
      "title": string,
      "skill_tag": string,
      "status": "not_started" | "in_progress" | "completed",
      "started_at": datetime or null,
      "completed_at": datetime or null,
      "has_quiz": bool,
      "quiz_passed": bool or null
    }
  ]
}
```
- `items` are the active path's **non-skipped** items ordered by `position`. Skipped items are not listed and not counted.
- `status`: `completed` if a `completed` event exists, `in_progress` if only `started` exists, otherwise `not_started`.
- `next_module_id`: the first item by position that is not completed, or `null` when all are completed.
- `completion_percent` = completed non-skipped items / all non-skipped items, as an integer with **half-up** rounding using integers: `(200 * completed + total) // (2 * total)`. The path always has at least one non-skipped item; guard against zero anyway (0%).
- `has_quiz`: the module has a **published** `module_quiz`. `quiz_passed`: `null` if there is no published quiz or its `pass_percent` is NULL; otherwise whether the learner has any attempt with `passed = true`.
- Never include `video_url`, `transcript`, ids of other users, `organization_id` or `user_id`.
- The endpoint is polled by the frontend (about every 10 seconds), so it must use a **constant number of queries** regardless of how many modules the path has.

### 3.2 Quiz for the learner (GET quiz)
`{quiz_id, title, pass_percent (int or null), attempts_count, questions: [{id, question_text, options: [{key, text}]}]}`. Questions ordered by `id`. **Never** include `correct_option`, `skill_tag`, `points` or any admin field. **404** if the module has no published quiz.

### 3.3 Attempt result (response of quiz submit)
`{attempt_id, attempt_number, total_score, passed (bool or null), pass_percent (int or null)}`. No per-question data.

---

## 4. Rules

### 4.1 Start
In one transaction: lock the enrollment row (`SELECT ... FOR UPDATE`, filtered by `user_id` and `organization_id`), check the preconditions and that the module is in the active path and not skipped, insert the `started` event (`ON CONFLICT DO NOTHING`), call `touch_enrollment_activity`, commit, and return the progress summary. Starting an already started module changes nothing.

### 4.2 Complete
In one transaction, under the same enrollment lock:
1. Same preconditions as start.
2. **Quiz gate:** if the module has a **published** `module_quiz` with `pass_percent` not NULL, require at least one attempt of that quiz by this enrollment with `passed = true`; otherwise **409** `"Pass the module quiz first"`. A draft quiz, no quiz, or a quiz without `pass_percent` means no gate.
3. Insert a `started` event if missing, then the `completed` event (both `ON CONFLICT DO NOTHING`).
4. Call `touch_enrollment_activity`.
5. **Enrollment completion:** if every non-skipped item of the active path now has a `completed` event, set `enrollments.status = 'completed'` and `completed_at = now`.
6. Commit and return the progress summary. Completing an already completed module is allowed and idempotent (200, nothing changes).

### 4.3 Quiz submit
Same pattern as the onboarding submit, in one transaction under the enrollment lock:
- The module must be in the active path and not skipped, with a published `module_quiz` (else 404).
- The answers must contain **exactly one entry for every question** of the quiz; `selected_option` may be `null`; an option key must be one of the question's keys. Otherwise **422** and nothing is saved.
- Compute `is_correct`, `total_score` with the existing `scoring.py` (half-up, weighted by points). `passed = total_score >= pass_percent` when `pass_percent` is not NULL, otherwise `NULL`. Computed once, never recomputed.
- `attempt_number` = the enrollment's previous attempts for this quiz + 1. A unique-constraint violation (a race) returns **409** `"Please try again"`, never 500.
- Insert the attempt and one `attempt_answers` row per question. Call `touch_enrollment_activity`. Do **not** auto-complete the module; the learner calls complete.
- Request schemas use `extra="forbid"`: a body with `total_score`, `passed`, `is_correct`, `attempt_number`, `module_id`, `enrollment_id`, `user_id` or `organization_id` returns **422**.

### 4.4 `touch_enrollment_activity` (all write actions)
Set `last_activity_at = now`. If the status is `dropped`, set `status = 'active'` and set `dropped_at` and `dropped_module_id` to NULL (the database requires these to stay consistent). Do not change any other status here.

---

## 5. Other requirements

- Use joins and grouped queries; no query per module (progress summary, enrollment list percent).
- Services own transactions: commit once on success, roll back on any exception. Unexpected errors return the existing generic 500.
- README: add a "Progress tracking" section (flow, the completion rules, the quiz gate, idempotency, polling the progress endpoint, known gaps in section 7).

---

## 6. Required tests (pytest, real PostgreSQL test database, existing fixtures)

**Authorization and tenancy**
1. For every route: no token returns 401, an admin token returns 403.
2. Another learner's enrollment (same or different organization) returns 404 on every route.
3. A module of another course or an unknown module returns 404; a skipped module returns 409 on start, complete, quiz GET and quiz submit.
4. A body with forbidden fields (`total_score`, `passed`, `is_correct`, `attempt_number`, `module_id`, `enrollment_id`, `user_id`, `organization_id`) returns 422 on quiz submit.

**Progress, start, complete**
5. Progress on a fresh path: all items `not_started`, 0 percent, `next_module_id` is the first non-skipped item by position, skipped items excluded from the list and from `total_count`. No active path returns 404 on GET and 409 on start and complete (also for `assessment_pending`).
6. Start inserts one `started` event and sets the module to `in_progress`; a second start changes nothing and **keeps the first `occurred_at`**; `last_activity_at` moves forward.
7. Complete (no quiz) inserts `started` (if missing) and `completed`; repeating it creates no new rows; the percent and `next_module_id` update correctly.
8. Percent rounding is half up (1 of 3 gives 33, 2 of 3 gives 67, 1 of 8 gives 13).
9. **Quiz gate:** complete returns 409 until a passing attempt exists (a failed attempt does not unlock it; a later passing attempt does). A draft quiz, no quiz, or a quiz with `pass_percent` NULL does not gate.
10. Completing the last non-skipped module sets the enrollment to `completed` with `completed_at`. Afterwards start, complete and quiz submit return 409 `"Course already completed"`, while GET progress still returns 100 percent.
11. Progress survives path regeneration: complete a module, create a new active path directly in the database (old one deactivated), and the completed module is still completed; a module that the new path skips no longer counts.
12. A `dropped` enrollment (set directly in the database with `dropped_at` and `dropped_module_id`) becomes `active` with both fields NULL after a start, complete or quiz submit, and the database constraint is satisfied.
13. `GET /learner/enrollments` and the detail endpoint show `completion_percent` (null without a path) with no N+1 queries.
14. The progress endpoint issues the **same number of SQL statements** for a path with 3 modules and one with 12 (count statements with a SQLAlchemy event listener).

**Module quiz**
15. GET quiz returns questions and options without `correct_option`, `skill_tag` or `points` (scan the raw JSON text), with `pass_percent` and `attempts_count`; 404 when the module has no published quiz or the quiz is a draft.
16. Submit scoring: correct `total_score`, `passed` true or false against `pass_percent`, `passed` NULL when `pass_percent` is NULL, `attempt_number` 1, 2, 3 on retakes, one `attempt_answers` row per question, and the response has no per-question data.
17. 422 cases (missing question, unknown id, duplicate id, a question from another quiz, an invalid option key) save nothing.
18. Atomicity: an injected failure while inserting answers leaves no attempt row.
19. A simulated unique-constraint race on `attempt_number` returns 409, not 500.
20. `quiz_passed` in the progress items is true after a passing attempt, false after only failing attempts, and null when there is no gate.

**Leaks and integrity**
21. No progress or quiz response contains `correct_option`, `organization_id`, `user_id`, `transcript`, `content_text`, `video_url` or any LLM field.
22. `progress_events` rows are never updated or deleted by any code path (assert row counts and timestamps stay unchanged after repeated actions).
23. All existing schema, auth, course-management, learner and path tests still pass.

---

## 7. Out of scope (README "Known gaps")

- Admin analytics, at-risk learners and the drop-off module reports (Part E).
- The daily drop-detection job and any email, including a course-completion email (Part D). This part only handles reactivation when a dropped learner acts.
- Locking modules until earlier ones are done.
- Retake limits or cooldowns for quizzes, and showing which answers were wrong.
- Tracking video playback or time spent.
- Quizzes for skipped modules.
- Real-time push (SSE). The frontend polls the progress endpoint.
- The frontend.

---

## 8. Definition of done

- All new tests pass together with all existing tests.
- No schema change and no new migration; `alembic check` reports no drift.
- No secret is committed. `.env` is untouched.
- README has the "Progress tracking" section.
- Final report: files created or changed, how to run the tests, test counts, any deviation from this spec with the reason, and any open question.

---

## 9. Build phases

1. **Read and start:** `touch_enrollment_activity`, the progress summary query (constant query count), `GET progress`, `POST start`, `completion_percent` on the enrollment endpoints. Tests 1 to 3, 5, 6, 8, 12 (start part), 13, 14, 21 (partial), 22.
2. **Complete and enrollment completion:** `POST complete` without the quiz gate yet, enrollment completion rule, regeneration survival. Tests 7, 10, 11, 12.
3. **Module quiz and gate:** quiz GET and submit, the gate in complete, `quiz_passed` and `has_quiz`, README, full suite and `alembic check`. Tests 4, 9, 15 to 21 and 23. Final report.
