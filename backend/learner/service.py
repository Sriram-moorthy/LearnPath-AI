"""Learner service: browse, enroll, enrollments, assessment, scoring."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.learner.scoring import ScoringInput, compute_scores
from backend.models.enrollment import Enrollment
from backend.repositories.assessment_repository import AssessmentRepository
from backend.repositories.attempt_repository import AttemptRepository
from backend.repositories.course_repository import CourseRepository
from backend.repositories.enrollment_repository import EnrollmentRepository
from backend.repositories.module_repository import ModuleRepository
from backend.repositories.question_repository import QuestionRepository


class LearnerError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _result_dict(attempt) -> dict:
    return {
        "attempt_id": attempt.id,
        "assessment_id": attempt.assessment_id,
        "total_score": attempt.total_score,
        "skill_scores": attempt.skill_scores,
        "submitted_at": attempt.submitted_at,
    }


class LearnerService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.course_repo = CourseRepository(db)
        self.module_repo = ModuleRepository(db)
        self.enrollment_repo = EnrollmentRepository(db)
        self.assessment_repo = AssessmentRepository(db)
        self.attempt_repo = AttemptRepository(db)
        self.question_repo = QuestionRepository(db)

    # ------------------------------------------------------------------
    # Browse
    # ------------------------------------------------------------------

    def list_courses(
        self,
        *,
        organization_id: int,
        user_id: int,
        page: int,
        page_size: int,
    ) -> dict:
        rows, total = self.course_repo.list_published_for_learner(
            organization_id=organization_id,
            user_id=user_id,
            page=page,
            page_size=page_size,
        )
        items = [
            {
                "id": course.id,
                "title": course.title,
                "description": course.description,
                "module_count": module_count,
                "enrollment_status": enrollment_status,
                "enrollment_id": enrollment_id,
            }
            for course, module_count, enrollment_status, enrollment_id in rows
        ]
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    def get_course_detail(
        self,
        *,
        course_id: int,
        organization_id: int,
        user_id: int,
    ) -> dict:
        result = self.course_repo.get_published_by_id_for_learner(
            course_id=course_id,
            organization_id=organization_id,
            user_id=user_id,
        )
        if result is None:
            raise LearnerError(404, "Course not found")
        course, enrollment_status, enrollment_id = result
        modules = self.module_repo.list_for_course(course.id)
        return {
            "id": course.id,
            "title": course.title,
            "description": course.description,
            "enrollment_status": enrollment_status,
            "enrollment_id": enrollment_id,
            "modules": [
                {
                    "id": m.id,
                    "title": m.title,
                    "description": m.description,
                    "difficulty": m.difficulty,
                    "skill_tag": m.skill_tag,
                    "duration_minutes": m.duration_minutes,
                }
                for m in modules
            ],
        }

    # ------------------------------------------------------------------
    # Enroll
    # ------------------------------------------------------------------

    def enroll(
        self,
        *,
        course_id: int,
        organization_id: int,
        user_id: int,
    ) -> dict:
        result = self.course_repo.get_published_by_id_for_learner(
            course_id=course_id,
            organization_id=organization_id,
            user_id=user_id,
        )
        if result is None:
            raise LearnerError(404, "Course not found")

        existing = self.enrollment_repo.get_by_user_and_course(user_id, course_id)
        if existing is not None:
            raise LearnerError(409, "Already enrolled in this course")

        course = result[0]
        try:
            enrollment = self.enrollment_repo.create(
                organization_id=course.organization_id,
                user_id=user_id,
                course_id=course_id,
            )
            self.db.commit()
            self.db.refresh(enrollment)
            return {
                "id": enrollment.id,
                "course_id": enrollment.course_id,
                "status": enrollment.status,
                "enrolled_at": enrollment.enrolled_at,
            }
        except IntegrityError as exc:
            self.db.rollback()
            if "uq_enrollments_user_course" in str(exc.orig):
                raise LearnerError(409, "Already enrolled in this course") from exc
            raise
        except Exception:
            self.db.rollback()
            raise

    # ------------------------------------------------------------------
    # Enrollments
    # ------------------------------------------------------------------

    def list_enrollments(
        self,
        *,
        user_id: int,
        organization_id: int,
        page: int,
        page_size: int,
    ) -> dict:
        rows, total = self.enrollment_repo.list_for_user(
            user_id=user_id,
            organization_id=organization_id,
            page=page,
            page_size=page_size,
        )
        items = [
            {
                "id": row["enrollment"].id,
                "course_id": row["enrollment"].course_id,
                "course_title": row["course_title"],
                "status": row["enrollment"].status,
                "enrolled_at": row["enrollment"].enrolled_at,
                "last_activity_at": row["enrollment"].last_activity_at,
                "onboarding_submitted": row["onboarding_submitted"],
                "has_active_path": row["has_active_path"],
                "completion_percent": row["completion_percent"],
            }
            for row in rows
        ]
        return {"items": items, "total": total, "page": page, "page_size": page_size}

    def get_enrollment(
        self,
        *,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
    ) -> dict:
        row = self.enrollment_repo.get_detail_for_user(
            enrollment_id, user_id, organization_id
        )
        if row is None:
            raise LearnerError(404, "Enrollment not found")
        enrollment = row["enrollment"]

        # Populate onboarding_result if the attempt exists
        assessment = self.assessment_repo.get_onboarding(enrollment.course_id)
        onboarding_result = None
        if assessment is not None:
            attempt = self.attempt_repo.get_onboarding_attempt(
                enrollment.id, assessment.id
            )
            if attempt is not None:
                onboarding_result = _result_dict(attempt)

        return {
            "id": enrollment.id,
            "course_id": enrollment.course_id,
            "course_title": row["course_title"],
            "status": enrollment.status,
            "enrolled_at": enrollment.enrolled_at,
            "last_activity_at": enrollment.last_activity_at,
            "onboarding_submitted": row["onboarding_submitted"],
            "has_active_path": row["has_active_path"],
            "completion_percent": row["completion_percent"],
            "onboarding_result": onboarding_result,
        }

    # ------------------------------------------------------------------
    # Assessment GET
    # ------------------------------------------------------------------

    def get_onboarding_assessment(
        self,
        *,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
    ) -> dict:
        enrollment = self.enrollment_repo.get_by_id_for_user(
            enrollment_id, user_id, organization_id
        )
        if enrollment is None:
            raise LearnerError(404, "Enrollment not found")

        course = self.course_repo.get_by_id_for_org(
            enrollment.course_id, organization_id
        )
        if course is None or course.status != "published":
            raise LearnerError(409, "Assessment is not available")

        assessment = self.assessment_repo.get_onboarding(enrollment.course_id)
        if assessment is None or assessment.status != "published":
            raise LearnerError(409, "Assessment is not available")

        existing = self.attempt_repo.get_onboarding_attempt(
            enrollment.id, assessment.id
        )
        if existing is not None:
            raise LearnerError(409, "Onboarding assessment already submitted")

        questions = self.question_repo.list_for_assessment(assessment.id)
        return {
            "assessment_id": assessment.id,
            "title": assessment.title,
            "questions": [
                {
                    "id": q.id,
                    "question_text": q.question_text,
                    "options": q.options,
                }
                for q in questions
            ],
        }

    # ------------------------------------------------------------------
    # Submit
    # ------------------------------------------------------------------

    def _validate_submit_answers(
        self,
        questions,
        raw_answers,
    ) -> dict[int, str | None]:
        question_ids = {q.id for q in questions}
        question_map = {q.id: q for q in questions}

        seen_ids: set[int] = set()
        answer_map: dict[int, str | None] = {}

        for item in raw_answers:
            if item.question_id in seen_ids:
                raise LearnerError(422, f"Duplicate question_id: {item.question_id}")
            seen_ids.add(item.question_id)

            if item.question_id not in question_ids:
                raise LearnerError(422, f"Unknown question_id: {item.question_id}")

            q = question_map[item.question_id]
            if item.selected_option is not None:
                valid_keys = {opt["key"] for opt in q.options}
                if item.selected_option not in valid_keys:
                    raise LearnerError(
                        422,
                        f"Invalid option '{item.selected_option}' for question {item.question_id}",
                    )

            answer_map[item.question_id] = item.selected_option

        missing = question_ids - seen_ids
        if missing:
            raise LearnerError(422, f"Missing answers for question(s): {sorted(missing)}")

        return answer_map

    def submit_onboarding(
        self,
        *,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
        request,
    ) -> dict:
        # Lock enrollment row for the duration of the transaction
        enrollment = self.db.execute(
            select(Enrollment)
            .where(
                Enrollment.id == enrollment_id,
                Enrollment.user_id == user_id,
                Enrollment.organization_id == organization_id,
            )
            .with_for_update()
        ).scalar_one_or_none()

        if enrollment is None:
            raise LearnerError(404, "Enrollment not found")

        course = self.course_repo.get_by_id_for_org(
            enrollment.course_id, organization_id
        )
        if course is None or course.status != "published":
            raise LearnerError(409, "Assessment is not available")

        assessment = self.assessment_repo.get_onboarding(enrollment.course_id)
        if assessment is None or assessment.status != "published":
            raise LearnerError(409, "Assessment is not available")

        existing = self.attempt_repo.get_onboarding_attempt(
            enrollment.id, assessment.id
        )
        if existing is not None:
            raise LearnerError(409, "Onboarding assessment already submitted")

        questions = self.question_repo.list_for_assessment(assessment.id)
        answer_map = self._validate_submit_answers(questions, request.answers)

        scoring_inputs = [
            ScoringInput(
                question_id=q.id,
                skill_tag=q.skill_tag,
                points=q.points,
                correct_option=q.correct_option,
            )
            for q in questions
        ]
        result = compute_scores(scoring_inputs, answer_map)

        answer_rows = [
            {
                "question_id": q.id,
                "selected_option": answer_map.get(q.id),
                "is_correct": (
                    answer_map.get(q.id) is not None
                    and answer_map.get(q.id) == q.correct_option
                ),
            }
            for q in questions
        ]

        try:
            attempt = self.attempt_repo.create_attempt(
                enrollment_id=enrollment.id,
                assessment_id=assessment.id,
                attempt_number=1,
                skill_scores=result.skill_scores,
                total_score=result.total_score,
                passed=None,
            )
            self.attempt_repo.bulk_create_answers(attempt.id, answer_rows)
            enrollment.last_activity_at = _utcnow()
            self.db.commit()
            self.db.refresh(attempt)
            return _result_dict(attempt)
        except IntegrityError as exc:
            self.db.rollback()
            if "uq_assessment_attempts_enrollment_assessment_attempt" in str(exc.orig):
                raise LearnerError(409, "Onboarding assessment already submitted") from exc
            raise
        except Exception:
            self.db.rollback()
            raise

    # ------------------------------------------------------------------
    # Result
    # ------------------------------------------------------------------

    def get_onboarding_result(
        self,
        *,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
    ) -> dict:
        enrollment = self.enrollment_repo.get_by_id_for_user(
            enrollment_id, user_id, organization_id
        )
        if enrollment is None:
            raise LearnerError(404, "Enrollment not found")

        assessment = self.assessment_repo.get_onboarding(enrollment.course_id)
        if assessment is None:
            raise LearnerError(404, "No result found")

        attempt = self.attempt_repo.get_onboarding_attempt(
            enrollment.id, assessment.id
        )
        if attempt is None:
            raise LearnerError(404, "No result found")

        return _result_dict(attempt)
