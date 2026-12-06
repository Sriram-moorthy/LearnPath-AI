# LearnPath AI: Learner Onboarding and Assessment Design (Part A)

Version 1.0 · 2026-12-04 · FastAPI · SQLAlchemy 2.x · PostgreSQL · pytest

Scope: the learner side up to and including the **onboarding assessment**: browse the company's published courses, enroll, take the onboarding assessment once, and get scores per skill. Path generation (Part B) and progress tracking (Part C) are **separate specs** and are out of scope here. Schema source of truth is `docs/db-design.md` (v1.1). Auth rules come from `docs/auth-design.md`. Admin course and assessment rules come from `docs/course-management-design.md`.

---

## 0. Instructions for Claude Code

1. Read `docs/db-design.md`, `docs/auth-design.md`, `docs/course-management-design.md` and this file fully before writing code. The database schema is **frozen**: do not add, rename or drop tables or columns, and do not write a new migration. If this feature seems to need a schema change, **stop and ask the user**.
2. If anything is unclear, contradictory or conflicts with the existing code, **stop and ask**. Do not guess.
3. **Follow the existing project:** inspect `backend/` first (layout, session handling, the auth dependencies such as `require_learner` and `CurrentUser`, the repository pattern, `tests/conftest.py` and its helpers for creating organizations, admins, learners, courses, modules and published assessments). Match it. Layering is `router -> service -> repository -> model`. Sync SQLAlchemy.
4. Scope is **only** what is in this file. Do not build path generation, module quizzes for learners, progress or completion endpoints, emails, jobs, retakes, un-enrolling, or any frontend.
5. Work in the phases in section 9. Run the full test suite after each phase. Do **not** run `git commit`; the user will review first.
6. Never write real secrets into files. Do not touch `.env`. No new configuration variables are needed.
7. The existing LLM layer is **not used** in this part. Tests must not need an LLM client.

---

## 1. Decisions already made (do not revisit)

- Every endpoint in this file uses `require_learner`. No token returns **401**. An admin token returns **403**.
- `organization_id` and `user_id` come only from the access token (`CurrentUser`), never from a request body, query string or path.
- A learner only sees **published** courses of **their own organization**. Anything else returns **404** (never 403).
- A learner only sees **their own** enrollments. Another learner's enrollment, even in the same organization, returns **404**.
- Learners enroll themselves (the admin does not enroll them). Enrollment starts with `status = 'assessment_pending'`.
- The onboarding assessment is taken **once** per enrollment (`attempt_number = 1`). Retakes are out of scope.
- `correct_option`, per-question correctness, `skill_tag` of a question and `points` are **never** sent to learners.
- The enrollment stays `assessment_pending` after the assessment is submitted. It becomes `active` only when a path is saved (`docs/db-design.md` section 4.D, built in Part B).
- Scores are computed **only on the server**.

---

## 2. Files and structure

Adapt names to the existing layout. Expected pieces:

- `backend/learner/`: `router.py`, `service.py`, `schemas.py`, `scoring.py` (a pure function with no database access).
- Repositories: `enrollment_repository`, `attempt_repository` (attempts and answers). Reuse the existing course, module and assessment repositories where they fit, but every learner query must filter by the learner's `organization_id` (and `user_id` for enrollments).
- Register the new router in the app factory.

---

## 3. Authorization and tenancy (applies to every endpoint)

- Courses: `status = 'published'` and `organization_id = <token org>`. Otherwise 404.
- Enrollments: `user_id = <token user>` and `organization_id = <token org>`. Otherwise 404.
- On enrollment, set `enrollment.organization_id` from the course (which equals the user's organization) and verify `course.organization_id == user.organization_id`.
- Service-layer invariant for attempts: `assessment.course_id == enrollment.course_id`.
- Request schemas use `extra="forbid"`. A body containing `user_id`, `organization_id`, `enrollment_id`, `course_id`, `assessment_id`, `attempt_number`, `total_score`, `skill_scores`, `is_correct` or `passed` returns **422**.
- All datetimes are timezone-aware UTC. Services own transactions: commit once on success, roll back on any exception.

---

## 4. Endpoints

### Conventions
- Pagination for list endpoints: `page` (default 1), `page_size` (default 20, max 100). Response `{items, total, page, page_size}`.
- Errors use `{"detail": "..."}`. Validation failures are 422. State conflicts are 409.

### 4.1 Browse courses

| Endpoint | Behavior |
|---|---|
| `GET /learner/courses` | Paginated published courses of the learner's organization, ordered by `created_at` descending. Each item: `id`, `title`, `description`, `module_count` (non-archived modules), `enrollment_status` (the learner's enrollment status, or `null` if not enrolled), `enrollment_id` (or `null`) |
| `GET /learner/courses/{course_id}` | One published course of the learner's organization with its non-archived modules ordered by `order_index`. Each module: `id`, `title`, `description`, `difficulty`, `skill_tag`, `duration_minutes`. **Do not include `video_url` or `transcript`** (they are shown later, through the learner's path). Also `enrollment_status` and `enrollment_id`. 404 otherwise |

### 4.2 Enroll

| Endpoint | Behavior |
|---|---|
| `POST /learner/courses/{course_id}/enroll` | No body. Course must be published and in the learner's organization (else 404). Creates an enrollment with `status = 'assessment_pending'`, `enrolled_at` and `last_activity_at = now`. **409** if the learner already has an enrollment for this course (check first, and also map a unique-constraint violation `uq_enrollments_user_course` from a race to 409). **201** with `{id, course_id, status, enrolled_at}` |

### 4.3 My enrollments

| Endpoint | Behavior |
|---|---|
| `GET /learner/enrollments` | Paginated list of the learner's own enrollments, newest first. Each item: `id`, `course_id`, `course_title`, `status`, `enrolled_at`, `last_activity_at`, `onboarding_submitted` (true if an onboarding attempt exists) |
| `GET /learner/enrollments/{enrollment_id}` | The learner's own enrollment (else 404) with the same fields plus `onboarding_result` (the result object from 4.5, or `null`) |

### 4.4 Take the onboarding assessment

| Endpoint | Behavior |
|---|---|
| `GET /learner/enrollments/{enrollment_id}/onboarding-assessment` | Returns the course's onboarding assessment for the learner to answer: `{assessment_id, title, questions: [{id, question_text, options: [{key, text}]}]}`. Questions ordered by `id`. **Never** include `correct_option`, `skill_tag`, `points` or any admin field. **409** if the learner already submitted (`"Onboarding assessment already submitted"`), if the course is no longer `published`, or if the onboarding assessment is not `published` (`"Assessment is not available"`). 404 if the enrollment is not the learner's |
| `POST /learner/enrollments/{enrollment_id}/onboarding-assessment/submit` | Body: `{"answers": [{"question_id": int, "selected_option": string or null}]}`. See submit rules below. **201** with the result object (4.5) |

**Submit rules**
1. Run in **one transaction**. First lock the enrollment row (`SELECT ... FOR UPDATE`, filtered by `user_id` and `organization_id`) so two simultaneous submits cannot both succeed.
2. The same availability checks as the GET (409 conditions).
3. The answers must contain **exactly one entry for every question** of the onboarding assessment: no missing, extra, duplicate or foreign question ids (**422**). `selected_option` may be `null` (skipped). If it is not null it must be one of that question's option keys, otherwise **422**.
4. Compute `is_correct` on the server (`selected_option == correct_option`). A skipped answer is incorrect.
5. Insert one `assessment_attempts` row: `attempt_number = 1`, `skill_scores`, `total_score`, `passed = NULL` (the onboarding assessment has no `pass_percent`), `submitted_at = now`. Insert one `attempt_answers` row per question (`selected_option` may be NULL).
6. Update `enrollments.last_activity_at = now`. Do **not** change `enrollments.status`.
7. If a unique-constraint violation on the attempt (`uq_assessment_attempts_enrollment_assessment_attempt`) occurs, return **409** `"Onboarding assessment already submitted"`.
8. Do not call any LLM here.

### 4.5 Result

| Endpoint | Behavior |
|---|---|
| `GET /learner/enrollments/{enrollment_id}/onboarding-result` | The result object, or **404** if the learner has not submitted yet (or the enrollment is not theirs) |

**Result object:** `{attempt_id, assessment_id, total_score, skill_scores, submitted_at}`. `skill_scores` is a map of normalized skill tag to percent, for example `{"python basics": 50, "sql": 100}`. It includes **every** skill tag that appears on the assessment's questions, even with score 0. Do not return per-question answers or which options were correct.

---

## 5. Scoring (`scoring.py`, pure function)

- Input: the questions (`id`, `skill_tag`, `points`, `correct_option`) and the answers. Output: `skill_scores` and `total_score`.
- For each skill tag: `earned` = sum of `points` of correctly answered questions with that tag, `possible` = sum of `points` of all questions with that tag. Percent = `earned / possible * 100`.
- `total_score` = total earned points / total possible points * 100.
- **Rounding is half up** (12.5 becomes 13), done with integers: `(200 * earned + possible) // (2 * possible)`. Do not use Python's `round`, which rounds half to even.
- Results are integers from 0 to 100 (the database enforces this for `total_score`).
- A tag with no correct answers scores 0. Every question has `points >= 1`, so `possible` is never 0 for an assessment with questions.

---

## 6. Other requirements

- Response schemas never include data the learner does not need: nothing from the `users` table, no admin ids, no `correct_option`.
- List endpoints must avoid N+1 queries (`module_count`, `course_title`, `onboarding_submitted` use joins or grouped queries).
- Unexpected errors return the existing generic 500 with no stack trace.
- README: add a "Learner flow" section covering browse, enroll, take the onboarding assessment, the result, the rules (one attempt, no answers revealed, status stays `assessment_pending` until the path is generated), and the known gaps in section 8.

---

## 7. Required tests (pytest, real PostgreSQL test database, existing fixtures)

**Authorization and tenancy**
1. For a sample endpoint of every learner route: no token returns 401, an admin token returns 403.
2. A learner of organization B gets 404 for organization A's course on detail and enroll, and A's courses never appear in B's list.
3. A learner cannot read or submit another learner's enrollment in the same organization (404 on get, onboarding-assessment, submit and result).
4. A body containing `user_id`, `organization_id`, `enrollment_id`, `total_score`, `skill_scores`, `is_correct` or `passed` returns 422.

**Browse and enroll**
5. The list shows only published courses of the learner's organization (drafts and archived hidden), supports pagination, and shows `enrollment_status` and `module_count` (archived modules excluded).
6. The detail shows non-archived modules in `order_index` order with no `video_url` or `transcript`. A draft course returns 404.
7. Enroll creates an `assessment_pending` enrollment with the course's organization. A second enroll returns 409. Draft, archived and other-organization courses return 404.
8. A unique-constraint race on enroll returns 409, not 500 (simulate by creating the enrollment between the check and the insert, or by calling the service with the existing row in place).

**Taking the assessment**
9. `GET .../onboarding-assessment` returns questions and options with ordered questions and **no** `correct_option`, `skill_tag` or `points` anywhere in the response body (assert on the raw JSON text).
10. It returns 409 when the onboarding assessment is unpublished, when the course is archived, and after the learner has submitted.

**Submit and scoring**
11. Scoring unit tests on the pure function: all correct (100 everywhere), all wrong or skipped (0), mixed answers across two tags, points weighting (a 3-point question counts three times), and half-up rounding (1 of 8 gives 13, not 12).
12. A full submit stores one attempt (`attempt_number = 1`, `passed IS NULL`) and one `attempt_answers` row per question; `is_correct` is computed by the server; a skipped answer has `selected_option IS NULL`; `skill_scores` contains every tag including 0 scores.
13. The submit returns 422 for: a missing question, an unknown question id, a duplicate question id, a question from another assessment, an option key that is not one of the question's keys, and a wrong body shape. Nothing is saved in any of these cases.
14. A second submit returns 409 and leaves exactly one attempt. A simulated unique-constraint race returns 409, not 500.
15. After a submit the enrollment status is still `assessment_pending` and `last_activity_at` has moved forward.
16. If saving fails halfway (inject an exception while inserting answers), no attempt row exists afterwards (atomic transaction).

**Results and lists**
17. `GET .../onboarding-result` returns 404 before the submit and the same scores as the submit response afterwards. It contains no per-question data.
18. `GET /learner/enrollments` lists only the caller's enrollments with correct `onboarding_submitted` values; `GET /learner/enrollments/{id}` includes `onboarding_result` after the submit.

**Regression**
19. No learner response anywhere contains the strings `correct_option`, `skill_tag` (on questions) or `points` (scan the responses of tests 9 and 12 to 18).
20. All existing schema, auth and course-management tests still pass.

---

## 8. Out of scope (README "Known gaps")

- Retaking the onboarding assessment. The schema supports `attempt_number`, but there is no endpoint.
- Path generation, the learner dashboard path view, module videos and transcripts (Part B).
- Module quizzes for learners, module completion, progress events and the progress bar (Part C).
- Un-enrolling, the dropped status and the drop-detection job.
- The welcome email (it is queued when the path is saved, in Part B).
- What happens to learners already enrolled when an admin later changes modules, tags or archives the course.
- An admin can unpublish an onboarding assessment of a published course while no attempts exist. Learners then get 409 until it is published again.
- The frontend.

---

## 9. Build phases

1. **Browse, enroll and enrollments:** routes in sections 4.1 to 4.3, repositories, tenancy rules. Tests 1 to 8, 18 (the list part) and the enrollment-related parts of 3 and 4.
2. **Assessment and scoring:** `scoring.py`, the assessment GET, the submit, the result. Tests 3, 4, 9 to 18 and 19.
3. **Hardening and docs:** the README section, a check that no learner response leaks admin data, the full suite and `alembic check`. Final report.

---

## 10. Definition of done

- All new tests pass together with all existing tests.
- No schema change and no new migration; `alembic check` reports no drift.
- No secret is committed. `.env` is untouched.
- README has the "Learner flow" section.
- Final report: files created or changed, how to run the tests, test counts, any deviation from this spec with the reason, and any open question.
