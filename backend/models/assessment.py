from datetime import datetime

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index,
    Integer, SmallInteger, String, text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from backend.db import Base


class Assessment(Base):
    __tablename__ = "assessments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["module_id", "course_id"],
            ["modules.id", "modules.course_id"],
            name="fk_assessments_module_course",
        ),
        CheckConstraint("ass_type IN ('onboarding','module_quiz')", name="ass_type"),
        CheckConstraint("status IN ('draft','published')", name="status"),
        CheckConstraint("pass_percent BETWEEN 0 AND 100", name="pass_percent"),
        CheckConstraint(
            "(ass_type = 'onboarding' AND module_id IS NULL) "
            "OR (ass_type = 'module_quiz' AND module_id IS NOT NULL)",
            name="type_module",
        ),
        CheckConstraint(
            "ass_type = 'module_quiz' OR pass_percent IS NULL",
            name="pass_percent_quiz_only",
        ),
        Index(
            "uq_assessments_one_onboarding_per_course",
            "course_id",
            unique=True,
            postgresql_where=text("ass_type = 'onboarding'"),
        ),
        Index(
            "uq_assessments_one_quiz_per_module",
            "module_id",
            unique=True,
            postgresql_where=text("ass_type = 'module_quiz'"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("courses.id"), nullable=False
    )
    module_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ass_type: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'draft'")
    )
    pass_percent: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
