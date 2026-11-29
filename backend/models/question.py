from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, SmallInteger, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from backend.db import Base


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (
        CheckConstraint("skill_tag = lower(btrim(skill_tag))", name="skill_tag_normalized"),
        CheckConstraint("jsonb_typeof(options) = 'array'", name="options_array"),
        CheckConstraint("points > 0", name="points"),
        Index("ix_questions_assessment_id", "assessment_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    assessment_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("assessments.id"), nullable=False
    )
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    options: Mapped[dict] = mapped_column(JSONB, nullable=False)
    correct_option: Mapped[str] = mapped_column(String(10), nullable=False)
    skill_tag: Mapped[str] = mapped_column(String(100), nullable=False)
    points: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=text("1")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
