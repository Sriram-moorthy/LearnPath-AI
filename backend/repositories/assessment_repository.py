"""Assessment repository."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.assessment import Assessment
from backend.models.assessment_attempt import AssessmentAttempt
from backend.models.course import Course


class AssessmentRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id_for_org(self, assessment_id: int, organization_id: int) -> Assessment | None:
        stmt = (
            select(Assessment)
            .join(Course, Course.id == Assessment.course_id)
            .where(
                Assessment.id == assessment_id,
                Course.organization_id == organization_id,
            )
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def get_module_quiz(self, module_id: int) -> Assessment | None:
        stmt = select(Assessment).where(
            Assessment.module_id == module_id,
            Assessment.ass_type == "module_quiz",
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def get_onboarding(self, course_id: int) -> Assessment | None:
        stmt = select(Assessment).where(
            Assessment.course_id == course_id,
            Assessment.ass_type == "onboarding",
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def create(
        self,
        *,
        course_id: int,
        module_id: int | None,
        ass_type: str,
        title: str,
        pass_percent: int | None = None,
        llm_model: str | None = None,
        generated_at: datetime | None = None,
    ) -> Assessment:
        assessment = Assessment(
            course_id=course_id,
            module_id=module_id,
            ass_type=ass_type,
            title=title,
            status="draft",
            pass_percent=pass_percent,
            llm_model=llm_model,
            generated_at=generated_at,
        )
        self.db.add(assessment)
        self.db.flush()
        return assessment

    def has_attempts(self, assessment_id: int) -> bool:
        stmt = (
            select(AssessmentAttempt.id)
            .where(AssessmentAttempt.assessment_id == assessment_id)
            .limit(1)
        )
        return self.db.execute(stmt).scalar_one_or_none() is not None
