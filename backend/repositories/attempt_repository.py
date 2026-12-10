"""Attempt and answer repository."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.assessment_attempt import AssessmentAttempt
from backend.models.attempt_answer import AttemptAnswer


class AttemptRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_onboarding_attempt(
        self, enrollment_id: int, assessment_id: int
    ) -> AssessmentAttempt | None:
        stmt = select(AssessmentAttempt).where(
            AssessmentAttempt.enrollment_id == enrollment_id,
            AssessmentAttempt.assessment_id == assessment_id,
            AssessmentAttempt.attempt_number == 1,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def create_attempt(
        self,
        *,
        enrollment_id: int,
        assessment_id: int,
        attempt_number: int,
        skill_scores: dict,
        total_score: int,
        passed: bool | None,
    ) -> AssessmentAttempt:
        attempt = AssessmentAttempt(
            enrollment_id=enrollment_id,
            assessment_id=assessment_id,
            attempt_number=attempt_number,
            skill_scores=skill_scores,
            total_score=total_score,
            passed=passed,
        )
        self.db.add(attempt)
        self.db.flush()
        return attempt

    def bulk_create_answers(
        self,
        attempt_id: int,
        answers: list[dict],
    ) -> None:
        """answers: list of {question_id, selected_option, is_correct}."""
        rows = [
            AttemptAnswer(
                attempt_id=attempt_id,
                question_id=a["question_id"],
                selected_option=a["selected_option"],
                is_correct=a["is_correct"],
            )
            for a in answers
        ]
        self.db.add_all(rows)
        self.db.flush()

    def count_attempts(self, enrollment_id: int, assessment_id: int) -> int:
        stmt = (
            select(func.count())
            .select_from(AssessmentAttempt)
            .where(
                AssessmentAttempt.enrollment_id == enrollment_id,
                AssessmentAttempt.assessment_id == assessment_id,
            )
        )
        return int(self.db.execute(stmt).scalar_one())

    def get_max_attempt_number(self, enrollment_id: int, assessment_id: int) -> int:
        stmt = select(
            func.coalesce(func.max(AssessmentAttempt.attempt_number), 0)
        ).where(
            AssessmentAttempt.enrollment_id == enrollment_id,
            AssessmentAttempt.assessment_id == assessment_id,
        )
        return int(self.db.execute(stmt).scalar_one())

    def has_passed_attempt(self, enrollment_id: int, assessment_id: int) -> bool:
        stmt = (
            select(AssessmentAttempt.id)
            .where(
                AssessmentAttempt.enrollment_id == enrollment_id,
                AssessmentAttempt.assessment_id == assessment_id,
                AssessmentAttempt.passed.is_(True),
            )
            .limit(1)
        )
        return self.db.execute(stmt).scalar_one_or_none() is not None
