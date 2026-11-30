"""Module repository."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.assessment import Assessment
from backend.models.module import Module
from backend.models.question import Question


class ModuleRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id_for_course(
        self,
        module_id: int,
        course_id: int,
        *,
        include_archived: bool = False,
    ) -> Module | None:
        stmt = select(Module).where(
            Module.id == module_id,
            Module.course_id == course_id,
        )
        if not include_archived:
            stmt = stmt.where(Module.archived_at.is_(None))
        return self.db.execute(stmt).scalar_one_or_none()

    def list_for_course(
        self,
        course_id: int,
        *,
        include_archived: bool = False,
    ) -> list[Module]:
        stmt = select(Module).where(Module.course_id == course_id)
        if not include_archived:
            stmt = stmt.where(Module.archived_at.is_(None))
        stmt = stmt.order_by(Module.order_index.asc(), Module.id.asc())
        return list(self.db.execute(stmt).scalars().all())

    def get_max_order_index(self, course_id: int) -> int:
        stmt = select(func.coalesce(func.max(Module.order_index), 0)).where(
            Module.course_id == course_id
        )
        return int(self.db.execute(stmt).scalar_one())

    def get_distinct_skill_tags(self, course_id: int) -> list[str]:
        stmt = (
            select(Module.skill_tag)
            .where(Module.course_id == course_id, Module.archived_at.is_(None))
            .distinct()
        )
        return list(self.db.execute(stmt).scalars().all())

    def get_quiz_summaries_for_course(self, course_id: int) -> dict[int, dict]:
        stmt = (
            select(
                Assessment.module_id,
                Assessment.id,
                Assessment.status,
                func.count(Question.id).label("question_count"),
            )
            .outerjoin(Question, Question.assessment_id == Assessment.id)
            .where(
                Assessment.course_id == course_id,
                Assessment.ass_type == "module_quiz",
                Assessment.module_id.is_not(None),
            )
            .group_by(Assessment.module_id, Assessment.id)
        )
        rows = self.db.execute(stmt).all()
        return {
            int(row.module_id): {
                "id": row.id,
                "status": row.status,
                "question_count": int(row.question_count),
            }
            for row in rows
        }

    def create(
        self,
        *,
        course_id: int,
        title: str,
        description: str,
        content_url: str,
        content_text: str | None,
        duration_minutes: int | None,
        difficulty: str,
        skill_tag: str,
        order_index: int,
    ) -> Module:
        module = Module(
            course_id=course_id,
            title=title,
            description=description,
            content_type="video",
            content_url=content_url,
            content_text=content_text,
            duration_minutes=duration_minutes,
            difficulty=difficulty,
            skill_tag=skill_tag,
            order_index=order_index,
        )
        self.db.add(module)
        self.db.flush()
        return module
