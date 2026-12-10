"""Enrollment repository."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.assessment import Assessment
from backend.models.assessment_attempt import AssessmentAttempt
from backend.models.course import Course
from backend.models.enrollment import Enrollment
from backend.models.learner_path import LearnerPath
from backend.repositories.progress_repository import ProgressRepository


class EnrollmentRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_user_and_course(self, user_id: int, course_id: int) -> Enrollment | None:
        stmt = select(Enrollment).where(
            Enrollment.user_id == user_id,
            Enrollment.course_id == course_id,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def create(
        self,
        *,
        organization_id: int,
        user_id: int,
        course_id: int,
    ) -> Enrollment:
        enrollment = Enrollment(
            organization_id=organization_id,
            user_id=user_id,
            course_id=course_id,
            status="assessment_pending",
        )
        self.db.add(enrollment)
        self.db.flush()
        return enrollment

    def get_by_id_for_user(
        self,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
    ) -> Enrollment | None:
        stmt = select(Enrollment).where(
            Enrollment.id == enrollment_id,
            Enrollment.user_id == user_id,
            Enrollment.organization_id == organization_id,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def _onboarding_submitted_subquery(self):
        return (
            select(AssessmentAttempt.id)
            .join(Assessment, Assessment.id == AssessmentAttempt.assessment_id)
            .where(
                AssessmentAttempt.enrollment_id == Enrollment.id,
                Assessment.ass_type == "onboarding",
            )
            .correlate(Enrollment)
            .exists()
        )

    def _has_active_path_subquery(self):
        return (
            select(LearnerPath.id)
            .where(
                LearnerPath.enrollment_id == Enrollment.id,
                LearnerPath.is_active.is_(True),
            )
            .correlate(Enrollment)
            .exists()
        )

    def list_for_user(
        self,
        *,
        user_id: int,
        organization_id: int,
        page: int,
        page_size: int,
    ) -> tuple[list[dict], int]:
        base_filter = [
            Enrollment.user_id == user_id,
            Enrollment.organization_id == organization_id,
        ]

        count_stmt = (
            select(func.count()).select_from(Enrollment).where(*base_filter)
        )
        total = self.db.execute(count_stmt).scalar_one()

        stmt = (
            select(
                Enrollment,
                Course.title.label("course_title"),
                self._onboarding_submitted_subquery().label("onboarding_submitted"),
                self._has_active_path_subquery().label("has_active_path"),
            )
            .join(Course, Course.id == Enrollment.course_id)
            .where(*base_filter)
            .order_by(Enrollment.enrolled_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = self.db.execute(stmt).all()
        enrollment_ids = [row[0].id for row in rows]
        percents = ProgressRepository(self.db).get_completion_percents_for_enrollments(
            enrollment_ids
        )
        return [
            {
                "enrollment": row[0],
                "course_title": row[1],
                "onboarding_submitted": bool(row[2]),
                "has_active_path": bool(row[3]),
                "completion_percent": (
                    percents.get(row[0].id, 0) if bool(row[3]) else None
                ),
            }
            for row in rows
        ], total

    def get_detail_for_user(
        self,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
    ) -> dict | None:
        stmt = (
            select(
                Enrollment,
                Course.title.label("course_title"),
                self._onboarding_submitted_subquery().label("onboarding_submitted"),
                self._has_active_path_subquery().label("has_active_path"),
            )
            .join(Course, Course.id == Enrollment.course_id)
            .where(
                Enrollment.id == enrollment_id,
                Enrollment.user_id == user_id,
                Enrollment.organization_id == organization_id,
            )
        )
        row = self.db.execute(stmt).one_or_none()
        if row is None:
            return None
        has_active_path = bool(row[3])
        completion_percent = None
        if has_active_path:
            percents = ProgressRepository(
                self.db
            ).get_completion_percents_for_enrollments([row[0].id])
            completion_percent = percents.get(row[0].id, 0)
        return {
            "enrollment": row[0],
            "course_title": row[1],
            "onboarding_submitted": bool(row[2]),
            "has_active_path": has_active_path,
            "completion_percent": completion_percent,
        }
