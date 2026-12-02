"""Question repository."""

from __future__ import annotations

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.models.assessment import Assessment
from backend.models.course import Course
from backend.models.question import Question


class QuestionRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id_for_org(
        self, question_id: int, organization_id: int
    ) -> tuple[Question, Assessment] | None:
        stmt = (
            select(Question, Assessment)
            .join(Assessment, Assessment.id == Question.assessment_id)
            .join(Course, Course.id == Assessment.course_id)
            .where(
                Question.id == question_id,
                Course.organization_id == organization_id,
            )
        )
        row = self.db.execute(stmt).one_or_none()
        if row is None:
            return None
        return row[0], row[1]

    def list_for_assessment(self, assessment_id: int) -> list[Question]:
        stmt = (
            select(Question)
            .where(Question.assessment_id == assessment_id)
            .order_by(Question.id.asc())
        )
        return list(self.db.execute(stmt).scalars().all())

    def count_for_assessment(self, assessment_id: int) -> int:
        stmt = (
            select(func.count())
            .select_from(Question)
            .where(Question.assessment_id == assessment_id)
        )
        return int(self.db.execute(stmt).scalar_one())

    def delete_for_assessment(self, assessment_id: int) -> int:
        stmt = delete(Question).where(Question.assessment_id == assessment_id)
        result = self.db.execute(stmt)
        self.db.flush()
        return result.rowcount or 0

    def create(
        self,
        *,
        assessment_id: int,
        question_text: str,
        options: list[dict[str, str]],
        correct_option: str,
        skill_tag: str,
        points: int = 1,
    ) -> Question:
        question = Question(
            assessment_id=assessment_id,
            question_text=question_text,
            options=options,
            correct_option=correct_option,
            skill_tag=skill_tag,
            points=points,
        )
        self.db.add(question)
        self.db.flush()
        return question

    def bulk_create(
        self,
        assessment_id: int,
        items: list[dict],
    ) -> list[Question]:
        questions = [
            Question(
                assessment_id=assessment_id,
                question_text=item["question_text"],
                options=item["options"],
                correct_option=item["correct_option"],
                skill_tag=item["skill_tag"],
                points=item.get("points", 1),
            )
            for item in items
        ]
        self.db.add_all(questions)
        self.db.flush()
        return questions

    def delete(self, question: Question) -> None:
        self.db.delete(question)
        self.db.flush()
