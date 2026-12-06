"""Course repository."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.assessment import Assessment
from backend.models.course import Course
from backend.models.enrollment import Enrollment
from backend.models.module import Module
from backend.models.question import Question


class CourseRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id_for_org(self, course_id: int, organization_id: int) -> Course | None:
        stmt = select(Course).where(
            Course.id == course_id,
            Course.organization_id == organization_id,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def create(
        self,
        *,
        organization_id: int,
        created_by: int,
        title: str,
        description: str | None,
    ) -> Course:
        course = Course(
            organization_id=organization_id,
            created_by=created_by,
            title=title,
            description=description,
            status="draft",
        )
        self.db.add(course)
        self.db.flush()
        return course

    def list_for_org(
        self,
        *,
        organization_id: int,
        page: int,
        page_size: int,
        status: str | None,
    ) -> tuple[list[tuple[Course, int]], int]:
        base_filter = [Course.organization_id == organization_id]
        if status is None:
            base_filter.append(Course.status.in_(["draft", "published"]))
        else:
            base_filter.append(Course.status == status)

        count_stmt = select(func.count()).select_from(Course).where(*base_filter)
        total = self.db.execute(count_stmt).scalar_one()

        stmt = (
            select(Course, func.count(Module.id).label("module_count"))
            .outerjoin(
                Module,
                (Module.course_id == Course.id) & (Module.archived_at.is_(None)),
            )
            .where(*base_filter)
            .group_by(Course.id)
            .order_by(Course.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = self.db.execute(stmt).all()
        return [(row[0], int(row[1])) for row in rows], total

    def get_onboarding_summary(self, course_id: int) -> dict | None:
        stmt = (
            select(
                Assessment.id,
                Assessment.status,
                func.count(Question.id).label("question_count"),
            )
            .outerjoin(Question, Question.assessment_id == Assessment.id)
            .where(
                Assessment.course_id == course_id,
                Assessment.ass_type == "onboarding",
            )
            .group_by(Assessment.id)
        )
        row = self.db.execute(stmt).one_or_none()
        if row is None:
            return None
        return {
            "id": row.id,
            "status": row.status,
            "question_count": int(row.question_count),
        }

    def list_published_for_learner(
        self,
        *,
        organization_id: int,
        user_id: int,
        page: int,
        page_size: int,
    ) -> tuple[list[tuple[Course, int, str | None, int | None]], int]:
        base_filter = [
            Course.organization_id == organization_id,
            Course.status == "published",
        ]

        count_stmt = select(func.count()).select_from(Course).where(*base_filter)
        total = self.db.execute(count_stmt).scalar_one()

        stmt = (
            select(
                Course,
                func.count(Module.id).label("module_count"),
                Enrollment.status.label("enrollment_status"),
                Enrollment.id.label("enrollment_id"),
            )
            .outerjoin(
                Module,
                (Module.course_id == Course.id) & (Module.archived_at.is_(None)),
            )
            .outerjoin(
                Enrollment,
                (Enrollment.course_id == Course.id) & (Enrollment.user_id == user_id),
            )
            .where(*base_filter)
            .group_by(Course.id, Enrollment.id, Enrollment.status)
            .order_by(Course.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = self.db.execute(stmt).all()
        return [(row[0], int(row[1]), row[2], row[3]) for row in rows], total

    def get_published_by_id_for_learner(
        self,
        *,
        course_id: int,
        organization_id: int,
        user_id: int,
    ) -> tuple[Course, str | None, int | None] | None:
        stmt = (
            select(
                Course,
                Enrollment.status.label("enrollment_status"),
                Enrollment.id.label("enrollment_id"),
            )
            .outerjoin(
                Enrollment,
                (Enrollment.course_id == Course.id) & (Enrollment.user_id == user_id),
            )
            .where(
                Course.id == course_id,
                Course.organization_id == organization_id,
                Course.status == "published",
            )
        )
        row = self.db.execute(stmt).one_or_none()
        if row is None:
            return None
        return row[0], row[1], row[2]

    def get_onboarding_question_skill_tags(self, assessment_id: int) -> set[str]:
        stmt = (
            select(Question.skill_tag)
            .where(Question.assessment_id == assessment_id)
            .distinct()
        )
        return set(self.db.execute(stmt).scalars().all())
