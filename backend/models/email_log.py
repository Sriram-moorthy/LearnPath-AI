from datetime import datetime

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from backend.db import Base


class EmailLog(Base):
    __tablename__ = "email_logs"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "email_type", "scheduled_for",
            name="uq_email_logs_user_type_scheduled",
        ),
        Index(
            "uq_email_logs_one_welcome_per_enrollment",
            "enrollment_id", "email_type",
            unique=True,
            postgresql_where=text("email_type = 'welcome'"),
        ),
        CheckConstraint(
            "email_type IN ('welcome','weekly_summary')", name="email_type"
        ),
        CheckConstraint(
            "status IN ('pending','sent','failed')", name="status"
        ),
        CheckConstraint(
            "email_type <> 'welcome' OR enrollment_id IS NOT NULL",
            name="welcome_enrollment",
        ),
        Index("ix_email_logs_status_scheduled_for", "status", "scheduled_for"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("organizations.id"), nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=False
    )
    enrollment_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("enrollments.id"), nullable=True
    )
    email_type: Mapped[str] = mapped_column(String(30), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    scheduled_for: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
