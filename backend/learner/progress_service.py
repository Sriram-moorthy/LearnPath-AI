"""Progress tracking service: progress summary, start, and activity helper."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.learner.scoring import ScoringInput, compute_scores
from backend.models.enrollment import Enrollment
from backend.repositories.assessment_repository import AssessmentRepository
from backend.repositories.attempt_repository import AttemptRepository
from backend.repositories.enrollment_repository import EnrollmentRepository
from backend.repositories.path_repository import PathRepository
from backend.repositories.progress_repository import ProgressRepository
from backend.repositories.question_repository import QuestionRepository


class ProgressError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def touch_enrollment_activity(
    enrollment: Enrollment,
    now: datetime | None = None,
) -> None:
    """Update last_activity_at and reactivate a dropped enrollment."""
    enrollment.last_activity_at = now or _utcnow()
    if enrollment.status == "dropped":
        enrollment.status = "active"
        enrollment.dropped_at = None
        enrollment.dropped_module_id = None


class ProgressService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.enrollment_repo = EnrollmentRepository(db)
        self.path_repo = PathRepository(db)
        self.progress_repo = ProgressRepository(db)
        self.assessment_repo = AssessmentRepository(db)
        self.attempt_repo = AttemptRepository(db)
        self.question_repo = QuestionRepository(db)

    def _lock_enrollment(
        self,
        *,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
    ) -> Enrollment:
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
            raise ProgressError(404, "Enrollment not found")
        return enrollment

    def _check_write_preconditions(
        self, enrollment: Enrollment, module_id: int
    ):
        path = self.path_repo.get_active_path(enrollment.id)
        if path is None:
            raise ProgressError(409, "Generate your path first")
        if enrollment.status == "completed":
            raise ProgressError(409, "Course already completed")
        if enrollment.status not in ("active", "dropped"):
            raise ProgressError(409, "Generate your path first")

        item = self.progress_repo.get_active_path_item(path.id, module_id)
        if item is None:
            raise ProgressError(404, "Module not found in your learning path")
        if item.is_skipped:
            raise ProgressError(409, "This module is skipped in your path")
        return path

    def get_progress(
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
            raise ProgressError(404, "Enrollment not found")

        summary = self.progress_repo.get_progress_summary(enrollment)
        if summary is None:
            raise ProgressError(404, "Learning path not found")
        return summary

    def start_module(
        self,
        *,
        enrollment_id: int,
        module_id: int,
        user_id: int,
        organization_id: int,
    ) -> dict:
        try:
            enrollment = self._lock_enrollment(
                enrollment_id=enrollment_id,
                user_id=user_id,
                organization_id=organization_id,
            )
            self._check_write_preconditions(enrollment, module_id)
            self.progress_repo.insert_event_once(
                enrollment_id=enrollment.id,
                module_id=module_id,
                event_type="started",
            )
            touch_enrollment_activity(enrollment)
            self.db.commit()
            self.db.refresh(enrollment)
            summary = self.progress_repo.get_progress_summary(enrollment)
            assert summary is not None
            return summary
        except Exception:
            self.db.rollback()
            raise

    def complete_module(
        self,
        *,
        enrollment_id: int,
        module_id: int,
        user_id: int,
        organization_id: int,
    ) -> dict:
        try:
            enrollment = self._lock_enrollment(
                enrollment_id=enrollment_id,
                user_id=user_id,
                organization_id=organization_id,
            )
            path = self._check_write_preconditions(enrollment, module_id)
            quiz = self.assessment_repo.get_module_quiz(module_id)
            if (
                quiz is not None
                and quiz.status == "published"
                and quiz.pass_percent is not None
                and not self.attempt_repo.has_passed_attempt(enrollment.id, quiz.id)
            ):
                raise ProgressError(409, "Pass the module quiz first")

            self.progress_repo.insert_event_once(
                enrollment_id=enrollment.id,
                module_id=module_id,
                event_type="started",
            )
            self.progress_repo.insert_event_once(
                enrollment_id=enrollment.id,
                module_id=module_id,
                event_type="completed",
            )
            now = _utcnow()
            touch_enrollment_activity(enrollment, now)
            if self.progress_repo.are_all_non_skipped_completed(
                enrollment.id, path.id
            ):
                enrollment.status = "completed"
                enrollment.completed_at = now

            self.db.commit()
            self.db.refresh(enrollment)
            summary = self.progress_repo.get_progress_summary(enrollment)
            assert summary is not None
            return summary
        except Exception:
            self.db.rollback()
            raise

    @staticmethod
    def _validate_quiz_answers(questions, raw_answers) -> dict[int, str | None]:
        question_ids = {q.id for q in questions}
        question_map = {q.id: q for q in questions}
        seen_ids: set[int] = set()
        answer_map: dict[int, str | None] = {}

        for item in raw_answers:
            if item.question_id in seen_ids:
                raise ProgressError(422, f"Duplicate question_id: {item.question_id}")
            seen_ids.add(item.question_id)

            if item.question_id not in question_ids:
                raise ProgressError(422, f"Unknown question_id: {item.question_id}")

            q = question_map[item.question_id]
            if item.selected_option is not None:
                valid_keys = {opt["key"] for opt in q.options}
                if item.selected_option not in valid_keys:
                    raise ProgressError(
                        422,
                        f"Invalid option '{item.selected_option}' for question {item.question_id}",
                    )
            answer_map[item.question_id] = item.selected_option

        missing = question_ids - seen_ids
        if missing:
            raise ProgressError(422, f"Missing answers for question(s): {sorted(missing)}")

        return answer_map

    def get_module_quiz(
        self,
        *,
        enrollment_id: int,
        module_id: int,
        user_id: int,
        organization_id: int,
    ) -> dict:
        enrollment = self.enrollment_repo.get_by_id_for_user(
            enrollment_id, user_id, organization_id
        )
        if enrollment is None:
            raise ProgressError(404, "Enrollment not found")

        path = self.path_repo.get_active_path(enrollment.id)
        if path is None:
            raise ProgressError(404, "Learning path not found")

        item = self.progress_repo.get_active_path_item(path.id, module_id)
        if item is None:
            raise ProgressError(404, "Module not found in your learning path")
        if item.is_skipped:
            raise ProgressError(409, "This module is skipped in your path")

        quiz = self.assessment_repo.get_module_quiz(module_id)
        if quiz is None or quiz.status != "published":
            raise ProgressError(404, "Module quiz not found")

        questions = self.question_repo.list_for_assessment(quiz.id)
        attempts_count = self.attempt_repo.count_attempts(enrollment.id, quiz.id)

        return {
            "quiz_id": quiz.id,
            "title": quiz.title,
            "pass_percent": quiz.pass_percent,
            "attempts_count": attempts_count,
            "questions": [
                {
                    "id": q.id,
                    "question_text": q.question_text,
                    "options": [
                        {"key": opt["key"], "text": opt["text"]} for opt in q.options
                    ],
                }
                for q in questions
            ],
        }

    def submit_module_quiz(
        self,
        *,
        enrollment_id: int,
        module_id: int,
        user_id: int,
        organization_id: int,
        request,
    ) -> dict:
        try:
            enrollment = self._lock_enrollment(
                enrollment_id=enrollment_id,
                user_id=user_id,
                organization_id=organization_id,
            )
            self._check_write_preconditions(enrollment, module_id)

            quiz = self.assessment_repo.get_module_quiz(module_id)
            if quiz is None or quiz.status != "published":
                raise ProgressError(404, "Module quiz not found")

            questions = self.question_repo.list_for_assessment(quiz.id)
            answer_map = self._validate_quiz_answers(questions, request.answers)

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
            passed = (
                result.total_score >= quiz.pass_percent
                if quiz.pass_percent is not None
                else None
            )
            attempt_number = (
                self.attempt_repo.get_max_attempt_number(enrollment.id, quiz.id) + 1
            )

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

            attempt = self.attempt_repo.create_attempt(
                enrollment_id=enrollment.id,
                assessment_id=quiz.id,
                attempt_number=attempt_number,
                skill_scores=result.skill_scores,
                total_score=result.total_score,
                passed=passed,
            )
            self.attempt_repo.bulk_create_answers(attempt.id, answer_rows)
            touch_enrollment_activity(enrollment)
            self.db.commit()
            self.db.refresh(attempt)
            return {
                "attempt_id": attempt.id,
                "attempt_number": attempt.attempt_number,
                "total_score": attempt.total_score,
                "passed": attempt.passed,
                "pass_percent": quiz.pass_percent,
            }
        except IntegrityError as exc:
            self.db.rollback()
            if "uq_assessment_attempts_enrollment_assessment_attempt" in str(exc.orig):
                raise ProgressError(409, "Please try again") from exc
            raise
        except Exception:
            self.db.rollback()
            raise
