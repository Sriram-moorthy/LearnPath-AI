"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-11-21

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. organizations
    op.create_table(
        "organizations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("slug", sa.String(255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_organizations"),
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
    )

    # 2. users
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("user_name", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_users_organization_id_organizations",
        ),
        sa.CheckConstraint("role IN ('admin','learner')", name="ck_users_role"),
        sa.CheckConstraint("email = lower(email)", name="ck_users_email_lowercase"),
    )
    op.create_index("ix_users_organization_id", "users", ["organization_id"])

    # 3. learner_profiles
    op.create_table(
        "learner_profiles",
        sa.Column("user_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("job_title", sa.String(255), nullable=True),
        sa.Column("experience_years", sa.SmallInteger(), nullable=True),
        sa.Column("weekly_hours", sa.SmallInteger(), nullable=True),
        sa.Column("goal", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("user_id", name="pk_learner_profiles"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_learner_profiles_user_id_users",
        ),
        sa.CheckConstraint(
            "experience_years BETWEEN 0 AND 60",
            name="ck_learner_profiles_experience_years",
        ),
        sa.CheckConstraint(
            "weekly_hours BETWEEN 1 AND 168",
            name="ck_learner_profiles_weekly_hours",
        ),
    )

    # 4. refresh_tokens
    op.create_table(
        "refresh_tokens",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(255), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaced_by_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_refresh_tokens"),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_refresh_tokens_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["replaced_by_id"],
            ["refresh_tokens.id"],
            name="fk_refresh_tokens_replaced_by_id_refresh_tokens",
        ),
    )
    op.create_index("ix_refresh_tokens_user_id", "refresh_tokens", ["user_id"])

    # 5. invitations
    op.create_table(
        "invitations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("invited_by", sa.Integer(), nullable=False),
        sa.Column("user_name", sa.String(255), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("job_title", sa.String(255), nullable=True),
        sa.Column("token_hash", sa.String(255), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("send_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_invitations"),
        sa.UniqueConstraint("token_hash", name="uq_invitations_token_hash"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_invitations_organization_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["invited_by"],
            ["users.id"],
            name="fk_invitations_invited_by_users",
        ),
        sa.CheckConstraint(
            "role IN ('admin','learner')", name="ck_invitations_role"
        ),
        sa.CheckConstraint(
            "email = lower(email)", name="ck_invitations_email_lowercase"
        ),
        sa.CheckConstraint(
            "NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name="ck_invitations_not_used_and_revoked",
        ),
    )
    op.create_index(
        "uq_invitations_one_pending_per_email",
        "invitations",
        ["email"],
        unique=True,
        postgresql_where=sa.text("used_at IS NULL AND revoked_at IS NULL"),
    )
    op.create_index(
        "ix_invitations_organization_id", "invitations", ["organization_id"]
    )

    # 6. courses
    op.create_table(
        "courses",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.String(20),
            server_default=sa.text("'draft'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_courses"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_courses_organization_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_courses_created_by_users",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "status IN ('draft','published','archived')", name="ck_courses_status"
        ),
    )
    op.create_index(
        "ix_courses_organization_id_status",
        "courses",
        ["organization_id", "status"],
    )

    # 7. modules
    op.create_table(
        "modules",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("course_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("content_type", sa.String(20), nullable=False),
        sa.Column("content_url", sa.String(2048), nullable=True),
        sa.Column("content_text", sa.Text(), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("difficulty", sa.String(20), nullable=False),
        sa.Column("skill_tag", sa.String(100), nullable=False),
        sa.Column("order_index", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_modules"),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name="fk_modules_course_id_courses",
        ),
        sa.UniqueConstraint(
            "course_id",
            "order_index",
            name="uq_modules_course_order",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.UniqueConstraint("id", "course_id", name="uq_modules_id_course"),
        sa.CheckConstraint(
            "content_type IN ('video','document','text')",
            name="ck_modules_content_type",
        ),
        sa.CheckConstraint(
            "(content_type IN ('video','document') AND content_url IS NOT NULL) "
            "OR (content_type = 'text' AND content_text IS NOT NULL)",
            name="ck_modules_content",
        ),
        sa.CheckConstraint(
            "duration_minutes > 0", name="ck_modules_duration_minutes"
        ),
        sa.CheckConstraint(
            "difficulty IN ('beginner','intermediate','advanced')",
            name="ck_modules_difficulty",
        ),
        sa.CheckConstraint(
            "skill_tag = lower(btrim(skill_tag))",
            name="ck_modules_skill_tag_normalized",
        ),
    )
    op.create_index("ix_modules_course_id", "modules", ["course_id"])

    # 8. assessments
    op.create_table(
        "assessments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("course_id", sa.Integer(), nullable=False),
        sa.Column("module_id", sa.Integer(), nullable=True),
        sa.Column("ass_type", sa.String(20), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column(
            "status",
            sa.String(20),
            server_default=sa.text("'draft'"),
            nullable=False,
        ),
        sa.Column("pass_percent", sa.SmallInteger(), nullable=True),
        sa.Column("llm_model", sa.String(100), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_assessments"),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name="fk_assessments_course_id_courses",
        ),
        sa.ForeignKeyConstraint(
            ["module_id", "course_id"],
            ["modules.id", "modules.course_id"],
            name="fk_assessments_module_course",
        ),
        sa.CheckConstraint(
            "ass_type IN ('onboarding','module_quiz')",
            name="ck_assessments_ass_type",
        ),
        sa.CheckConstraint(
            "status IN ('draft','published')", name="ck_assessments_status"
        ),
        sa.CheckConstraint(
            "pass_percent BETWEEN 0 AND 100", name="ck_assessments_pass_percent"
        ),
        sa.CheckConstraint(
            "(ass_type = 'onboarding' AND module_id IS NULL) "
            "OR (ass_type = 'module_quiz' AND module_id IS NOT NULL)",
            name="ck_assessments_type_module",
        ),
        sa.CheckConstraint(
            "ass_type = 'module_quiz' OR pass_percent IS NULL",
            name="ck_assessments_pass_percent_quiz_only",
        ),
    )
    op.create_index(
        "uq_assessments_one_onboarding_per_course",
        "assessments",
        ["course_id"],
        unique=True,
        postgresql_where=sa.text("ass_type = 'onboarding'"),
    )
    op.create_index(
        "uq_assessments_one_quiz_per_module",
        "assessments",
        ["module_id"],
        unique=True,
        postgresql_where=sa.text("ass_type = 'module_quiz'"),
    )

    # 9. questions
    op.create_table(
        "questions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("assessment_id", sa.Integer(), nullable=False),
        sa.Column("question_text", sa.Text(), nullable=False),
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("correct_option", sa.String(10), nullable=False),
        sa.Column("skill_tag", sa.String(100), nullable=False),
        sa.Column(
            "points",
            sa.SmallInteger(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_questions"),
        sa.ForeignKeyConstraint(
            ["assessment_id"],
            ["assessments.id"],
            name="fk_questions_assessment_id_assessments",
        ),
        sa.CheckConstraint(
            "skill_tag = lower(btrim(skill_tag))",
            name="ck_questions_skill_tag_normalized",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(options) = 'array'", name="ck_questions_options_array"
        ),
        sa.CheckConstraint("points > 0", name="ck_questions_points"),
    )
    op.create_index(
        "ix_questions_assessment_id", "questions", ["assessment_id"]
    )

    # 10. enrollments
    op.create_table(
        "enrollments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("course_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(30),
            server_default=sa.text("'assessment_pending'"),
            nullable=False,
        ),
        sa.Column(
            "enrolled_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_activity_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("dropped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dropped_module_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_enrollments"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_enrollments_organization_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_enrollments_user_id_users",
        ),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name="fk_enrollments_course_id_courses",
        ),
        sa.ForeignKeyConstraint(
            ["dropped_module_id"],
            ["modules.id"],
            name="fk_enrollments_dropped_module_id_modules",
        ),
        sa.UniqueConstraint(
            "user_id", "course_id", name="uq_enrollments_user_course"
        ),
        sa.CheckConstraint(
            "status IN ('assessment_pending','active','completed','dropped')",
            name="ck_enrollments_status",
        ),
        sa.CheckConstraint(
            "(status = 'dropped') = (dropped_at IS NOT NULL)",
            name="ck_enrollments_dropped_consistency",
        ),
    )
    op.create_index("ix_enrollments_course_id", "enrollments", ["course_id"])
    op.create_index(
        "ix_enrollments_organization_id_status",
        "enrollments",
        ["organization_id", "status"],
    )
    op.create_index(
        "ix_enrollments_status_last_activity",
        "enrollments",
        ["status", "last_activity_at"],
    )

    # 11. assessment_attempts
    op.create_table(
        "assessment_attempts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("enrollment_id", sa.Integer(), nullable=False),
        sa.Column("assessment_id", sa.Integer(), nullable=False),
        sa.Column(
            "attempt_number",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "skill_scores",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("total_score", sa.SmallInteger(), nullable=False),
        sa.Column("passed", sa.Boolean(), nullable=True),
        sa.Column(
            "submitted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_assessment_attempts"),
        sa.ForeignKeyConstraint(
            ["enrollment_id"],
            ["enrollments.id"],
            name="fk_assessment_attempts_enrollment_id_enrollments",
        ),
        sa.ForeignKeyConstraint(
            ["assessment_id"],
            ["assessments.id"],
            name="fk_assessment_attempts_assessment_id_assessments",
        ),
        sa.UniqueConstraint(
            "enrollment_id",
            "assessment_id",
            "attempt_number",
            name="uq_assessment_attempts_enrollment_assessment_attempt",
        ),
        sa.CheckConstraint(
            "attempt_number >= 1", name="ck_assessment_attempts_attempt_number"
        ),
        sa.CheckConstraint(
            "total_score BETWEEN 0 AND 100",
            name="ck_assessment_attempts_total_score",
        ),
    )
    op.create_index(
        "ix_assessment_attempts_enrollment_id",
        "assessment_attempts",
        ["enrollment_id"],
    )

    # 12. attempt_answers
    op.create_table(
        "attempt_answers",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("attempt_id", sa.Integer(), nullable=False),
        sa.Column("question_id", sa.Integer(), nullable=False),
        sa.Column("selected_option", sa.String(10), nullable=True),
        sa.Column("is_correct", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_attempt_answers"),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["assessment_attempts.id"],
            name="fk_attempt_answers_attempt_id_assessment_attempts",
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name="fk_attempt_answers_question_id_questions",
        ),
        sa.UniqueConstraint(
            "attempt_id",
            "question_id",
            name="uq_attempt_answers_attempt_question",
        ),
    )

    # 13. learner_paths
    op.create_table(
        "learner_paths",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("enrollment_id", sa.Integer(), nullable=False),
        sa.Column("attempt_id", sa.Integer(), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "fallback_used",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("llm_model", sa.String(100), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column(
            "raw_response",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_learner_paths"),
        sa.ForeignKeyConstraint(
            ["enrollment_id"],
            ["enrollments.id"],
            name="fk_learner_paths_enrollment_id_enrollments",
        ),
        sa.ForeignKeyConstraint(
            ["attempt_id"],
            ["assessment_attempts.id"],
            name="fk_learner_paths_attempt_id_assessment_attempts",
        ),
    )
    op.create_index(
        "uq_learner_paths_one_active_per_enrollment",
        "learner_paths",
        ["enrollment_id"],
        unique=True,
        postgresql_where=sa.text("is_active"),
    )
    op.create_index(
        "ix_learner_paths_enrollment_id", "learner_paths", ["enrollment_id"]
    )

    # 14. learner_path_items
    op.create_table(
        "learner_path_items",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("path_id", sa.Integer(), nullable=False),
        sa.Column("module_id", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=True),
        sa.Column(
            "is_skipped",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_learner_path_items"),
        sa.ForeignKeyConstraint(
            ["path_id"],
            ["learner_paths.id"],
            name="fk_learner_path_items_path_id_learner_paths",
        ),
        sa.ForeignKeyConstraint(
            ["module_id"],
            ["modules.id"],
            name="fk_learner_path_items_module_id_modules",
        ),
        sa.UniqueConstraint(
            "path_id", "module_id", name="uq_learner_path_items_path_module"
        ),
        sa.UniqueConstraint(
            "path_id", "position", name="uq_learner_path_items_path_position"
        ),
        sa.CheckConstraint(
            "(is_skipped AND position IS NULL) "
            "OR (NOT is_skipped AND position IS NOT NULL AND position >= 1)",
            name="ck_learner_path_items_skip_position",
        ),
    )

    # 15. progress_events
    op.create_table(
        "progress_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("enrollment_id", sa.Integer(), nullable=False),
        sa.Column("module_id", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(20), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_progress_events"),
        sa.ForeignKeyConstraint(
            ["enrollment_id"],
            ["enrollments.id"],
            name="fk_progress_events_enrollment_id_enrollments",
        ),
        sa.ForeignKeyConstraint(
            ["module_id"],
            ["modules.id"],
            name="fk_progress_events_module_id_modules",
        ),
        sa.UniqueConstraint(
            "enrollment_id",
            "module_id",
            "event_type",
            name="uq_progress_events_enrollment_module_type",
        ),
        sa.CheckConstraint(
            "event_type IN ('started','completed')",
            name="ck_progress_events_event_type",
        ),
    )
    op.create_index(
        "ix_progress_events_enrollment_id",
        "progress_events",
        ["enrollment_id"],
    )
    op.create_index(
        "ix_progress_events_module_id_event_type",
        "progress_events",
        ["module_id", "event_type"],
    )

    # 16. email_logs
    op.create_table(
        "email_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("enrollment_id", sa.Integer(), nullable=True),
        sa.Column("email_type", sa.String(30), nullable=False),
        sa.Column("subject", sa.String(255), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "status",
            sa.String(20),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_email_logs"),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_email_logs_organization_id_organizations",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_email_logs_user_id_users",
        ),
        sa.ForeignKeyConstraint(
            ["enrollment_id"],
            ["enrollments.id"],
            name="fk_email_logs_enrollment_id_enrollments",
        ),
        sa.UniqueConstraint(
            "user_id",
            "email_type",
            "scheduled_for",
            name="uq_email_logs_user_type_scheduled",
        ),
        sa.CheckConstraint(
            "email_type IN ('welcome','weekly_summary')",
            name="ck_email_logs_email_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending','sent','failed')",
            name="ck_email_logs_status",
        ),
        sa.CheckConstraint(
            "email_type <> 'welcome' OR enrollment_id IS NOT NULL",
            name="ck_email_logs_welcome_enrollment",
        ),
    )
    op.create_index(
        "uq_email_logs_one_welcome_per_enrollment",
        "email_logs",
        ["enrollment_id", "email_type"],
        unique=True,
        postgresql_where=sa.text("email_type = 'welcome'"),
    )
    op.create_index(
        "ix_email_logs_status_scheduled_for",
        "email_logs",
        ["status", "scheduled_for"],
    )


def downgrade() -> None:
    op.drop_table("email_logs")
    op.drop_table("progress_events")
    op.drop_table("learner_path_items")
    op.drop_table("learner_paths")
    op.drop_table("attempt_answers")
    op.drop_table("assessment_attempts")
    op.drop_table("enrollments")
    op.drop_table("questions")
    op.drop_table("assessments")
    op.drop_table("modules")
    op.drop_table("courses")
    op.drop_table("invitations")
    op.drop_table("refresh_tokens")
    op.drop_table("learner_profiles")
    op.drop_table("users")
    op.drop_table("organizations")
