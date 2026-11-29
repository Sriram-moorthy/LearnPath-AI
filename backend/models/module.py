from datetime import datetime

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from backend.db import Base


class Module(Base):
    __tablename__ = "modules"
    __table_args__ = (
        UniqueConstraint(
            "course_id", "order_index",
            name="uq_modules_course_order",
            deferrable=True, initially="DEFERRED",
        ),
        UniqueConstraint("id", "course_id", name="uq_modules_id_course"),
        CheckConstraint("content_type IN ('video','document','text')", name="content_type"),
        CheckConstraint(
            "(content_type IN ('video','document') AND content_url IS NOT NULL) "
            "OR (content_type = 'text' AND content_text IS NOT NULL)",
            name="content",
        ),
        CheckConstraint("duration_minutes > 0", name="duration_minutes"),
        CheckConstraint(
            "difficulty IN ('beginner','intermediate','advanced')", name="difficulty"
        ),
        CheckConstraint("skill_tag = lower(btrim(skill_tag))", name="skill_tag_normalized"),
        Index("ix_modules_course_id", "course_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("courses.id"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_type: Mapped[str] = mapped_column(String(20), nullable=False)
    content_url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    content_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    difficulty: Mapped[str] = mapped_column(String(20), nullable=False)
    skill_tag: Mapped[str] = mapped_column(String(100), nullable=False)
    order_index: Mapped[int] = mapped_column(Integer, nullable=False)
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
