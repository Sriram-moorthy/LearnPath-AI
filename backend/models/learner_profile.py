from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, SmallInteger, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from backend.db import Base


class LearnerProfile(Base):
    __tablename__ = "learner_profiles"
    __table_args__ = (
        CheckConstraint("experience_years BETWEEN 0 AND 60", name="experience_years"),
        CheckConstraint("weekly_hours BETWEEN 1 AND 168", name="weekly_hours"),
    )

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id"), primary_key=True, autoincrement=False
    )
    job_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    experience_years: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    weekly_hours: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    goal: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
