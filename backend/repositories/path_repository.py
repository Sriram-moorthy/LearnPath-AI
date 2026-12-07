"""Path repository: learner_paths, learner_path_items, welcome email_logs."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from backend.models.email_log import EmailLog
from backend.models.enrollment import Enrollment
from backend.models.learner_path import LearnerPath
from backend.models.learner_path_item import LearnerPathItem
from backend.models.module import Module


class PathRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def has_active_path_subquery(self):
        """Correlated EXISTS subquery: True when the enrollment has an active path."""
        return (
            select(LearnerPath.id)
            .where(
                LearnerPath.enrollment_id == Enrollment.id,
                LearnerPath.is_active.is_(True),
            )
            .correlate(Enrollment)
            .exists()
        )

    def get_active_path(self, enrollment_id: int) -> LearnerPath | None:
        stmt = select(LearnerPath).where(
            LearnerPath.enrollment_id == enrollment_id,
            LearnerPath.is_active.is_(True),
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def has_active_path(self, enrollment_id: int) -> bool:
        return self.get_active_path(enrollment_id) is not None

    def get_path_count(self, enrollment_id: int) -> int:
        stmt = (
            select(func.count())
            .select_from(LearnerPath)
            .where(LearnerPath.enrollment_id == enrollment_id)
        )
        return int(self.db.execute(stmt).scalar_one())

    def deactivate_all_active_paths(self, enrollment_id: int) -> None:
        stmt = (
            update(LearnerPath)
            .where(
                LearnerPath.enrollment_id == enrollment_id,
                LearnerPath.is_active.is_(True),
            )
            .values(is_active=False)
        )
        self.db.execute(stmt)

    def create_path(
        self,
        *,
        enrollment_id: int,
        attempt_id: int,
        fallback_used: bool,
        llm_model: str | None,
        latency_ms: int | None,
        raw_response: dict | None,
    ) -> LearnerPath:
        path = LearnerPath(
            enrollment_id=enrollment_id,
            attempt_id=attempt_id,
            is_active=True,
            fallback_used=fallback_used,
            llm_model=llm_model,
            latency_ms=latency_ms,
            raw_response=raw_response,
        )
        self.db.add(path)
        self.db.flush()
        return path

    def create_path_items(self, path_id: int, items: list[dict]) -> None:
        """items: list of {module_id, position, is_skipped, reason}"""
        rows = [
            LearnerPathItem(
                path_id=path_id,
                module_id=item["module_id"],
                position=item["position"],
                is_skipped=item["is_skipped"],
                reason=item["reason"],
            )
            for item in items
        ]
        self.db.add_all(rows)
        self.db.flush()

    def insert_welcome_email_once(
        self,
        *,
        organization_id: int,
        user_id: int,
        enrollment_id: int,
        course_title: str,
        path_fallback: bool,
        now: datetime,
    ) -> None:
        payload = {"course_title": course_title, "path_fallback": path_fallback}
        stmt = (
            pg_insert(EmailLog)
            .values(
                organization_id=organization_id,
                user_id=user_id,
                enrollment_id=enrollment_id,
                email_type="welcome",
                status="pending",
                attempts=0,
                scheduled_for=now,
                payload=payload,
            )
            .on_conflict_do_nothing(
                index_elements=["enrollment_id", "email_type"],
                index_where=text("email_type = 'welcome'"),
            )
        )
        self.db.execute(stmt)

    def get_active_path_with_items(self, enrollment_id: int) -> dict | None:
        path = self.get_active_path(enrollment_id)
        if path is None:
            return None

        stmt = (
            select(
                LearnerPathItem.module_id,
                LearnerPathItem.position,
                LearnerPathItem.is_skipped,
                LearnerPathItem.reason,
                Module.title,
                Module.description,
                Module.difficulty,
                Module.skill_tag,
                Module.duration_minutes,
                Module.content_url,
                Module.order_index,
            )
            .join(Module, Module.id == LearnerPathItem.module_id)
            .where(LearnerPathItem.path_id == path.id)
        )
        rows = self.db.execute(stmt).all()

        placed = sorted(
            [r for r in rows if not r.is_skipped],
            key=lambda r: r.position,
        )
        skipped = sorted(
            [r for r in rows if r.is_skipped],
            key=lambda r: r.order_index,
        )

        items = [
            {
                "module_id": r.module_id,
                "position": r.position,
                "is_skipped": r.is_skipped,
                "reason": r.reason,
                "title": r.title,
                "description": r.description,
                "difficulty": r.difficulty,
                "skill_tag": r.skill_tag,
                "duration_minutes": r.duration_minutes,
                "video_url": r.content_url,
            }
            for r in placed + skipped
        ]

        return {
            "path_id": path.id,
            "enrollment_id": path.enrollment_id,
            "fallback_used": path.fallback_used,
            "created_at": path.created_at,
            "items": items,
        }
