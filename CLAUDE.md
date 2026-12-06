# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

LearnPath-AI is a learning path generator that creates personalized module sequences for learners based on onboarding assessment results. It uses LLM-powered path generation and quiz creation. The backend is a Python/FastAPI API with PostgreSQL, SQLAlchemy 2.x, and Alembic migrations.

## Commands

```bash
# Install dependencies (uses uv, not pip)
uv sync

# Run the dev server
uv run uvicorn backend.main:app --reload

# Run all tests (requires a running PostgreSQL instance)
uv run pytest

# Run a single test
uv run pytest tests/test_file.py::test_name -v

# Alembic migrations
uv run alembic upgrade head
uv run alembic downgrade base
uv run alembic revision --autogenerate -m "description"
```

## Environment setup

Minimum required vars in `backend/.env`:

```
DATABASE_URL=postgresql+psycopg2://user:pass@localhost/learnpath_ai
JWT_SECRET=<at-least-32-chars>
```

LLM-related (optional for local dev — set `LLM_PROVIDER=fake` to skip real calls):

```
LLM_PROVIDER=gemini          # or fake
LLM_API_KEY=<gemini-key>
LLM_MODEL=gemini-2.0-flash
```

SMTP vars (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`) are only needed when testing email flows. The `%` character in `DATABASE_URL` passwords must be escaped as `%%` due to `configparser` reading `alembic.ini`.

## Architecture

- **Layered backend:** `router -> service -> repository -> model`. Models and migrations are the current focus; endpoints, services, and jobs are built only when explicitly requested.
- **Database schema source of truth:** `docs/db-design.md` defines all 16 tables, columns, types, constraints, and indexes. Implement exactly what it specifies — do not add, rename, or drop tables/columns without asking.
- **SQLAlchemy 2.x style:** typed models with `Mapped[...]` and `mapped_column`, `JSONB` from `sqlalchemy.dialects.postgresql`, `DateTime(timezone=True)`.
- **Enum columns:** use `varchar` + named `CheckConstraint`, never native PostgreSQL enum types.
- **Naming convention:** constraint names are generated via SQLAlchemy `MetaData` naming convention (defined in `docs/db-design.md` section 1). Explicitly named constraints in the design doc must use those exact names.
- **Multi-tenancy:** `organization_id` comes from JWT claims, never from request bodies. Repository methods always filter by `organization_id`. Cross-tenant access returns 404, not 403.
- **Soft deletes only:** users are deactivated (`is_active=false`), courses archived (`status='archived'`), modules soft-deleted (`archived_at`). No hard deletes of core data.
- **App factory:** `backend/main.py` exports `create_app(email_sender=..., llm_client=...)` for dependency injection in tests. The module-level `app = create_app()` is what uvicorn serves.
- **Shared dependency injection via `app.state`:** `app.state.email_sender` and `app.state.llm_client` are set at startup; routers retrieve them with `request.app.state.*`.
- **Tenancy helpers:** `backend/services/tenancy.py` provides `get_course_for_admin`, `get_module_for_admin`, etc. — use these instead of calling repositories directly in routers to get consistent 404 enforcement.
- **LLM layer:** `backend/llm/client.py` defines the abstract `LLMClient` interface. `GeminiClient` is used in production; `FakeLLMClient` is used in tests and when `LLM_PROVIDER=fake`. `CircuitBreaker` is wired into `GeminiClient` and checked in `generators.py`. `generate_module_quiz` and `generate_onboarding_assessment` in `backend/llm/generators.py` are the two entry points, and both apply retry logic and strict output validation before returning.
- **Rate limiting:** `slowapi` is attached to the app. Auth login endpoint uses `LOGIN_RATE_LIMIT` (default `10/minute`); LLM generation endpoints use `GENERATE_RATE_LIMIT` (default `10/hour`).

## Testing

Tests run against a dedicated database named `<dev_db>_test` (auto-created if missing). Key fixtures in `tests/conftest.py`:

- `conn` — raw `psycopg2` connection; each test rolls back on teardown.
- `db_session` — SQLAlchemy `Session` wrapping `conn`; use for ORM-level tests.
- `app` / `client` — FastAPI `TestClient` with `FakeLLMClient` and `FakeEmailSender` injected; `get_db_session` is overridden to use the rolled-back session.

Helper functions (`make_org`, `make_user`, `make_course`, `make_module`, `make_enrollment`, `make_assessment`, `make_attempt`, `make_invitation`, `make_path`) in `conftest.py` insert rows via raw SQL — use them to build test data rather than duplicating INSERT statements.

Set `TEST_DATABASE_URL` explicitly to point tests at a different host/DB.

## Key design decisions

- **Invitation-based onboarding:** learners get accounts via emailed set-password links (`invitations` table), not temporary passwords. The `users` row is created only on invitation acceptance.
- **Assessment quiz generation:** LLM generates quizzes as `draft` when a module with `content_text` is created/published. Admins must publish before learners can take them.
- **Path generation fallback:** if LLM fails or returns invalid output, save a fallback path (all modules in `order_index` order, `fallback_used=true`).
- **Deferrable constraints:** `uq_modules_course_order` is `DEFERRABLE INITIALLY DEFERRED` to allow reordering within a transaction — must be a `UniqueConstraint`, not an `Index`.
- **Autogenerated migrations need manual review:** Alembic autogenerate can miss partial index `WHERE` clauses, deferrable settings, and CHECK constraints. Always compare against `docs/db-design.md`.

## Environment

- Python 3.13, managed with uv
- PostgreSQL 15+
- Database connection configured via `DATABASE_URL` in `backend/.env`
