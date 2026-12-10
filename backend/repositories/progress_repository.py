"""Progress tracking repository: progress_events and progress summary queries."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from backend.models.assessment import Assessment
from backend.models.assessment_attempt import AssessmentAttempt
from backend.models.enrollment import Enrollment
from backend.models.learner_path import LearnerPath
from backend.models.learner_path_item import LearnerPathItem
from backend.models.module import Module
from backend.models.progress_event import ProgressEvent


def compute_completion_percent(completed: int, total: int) -> int:
    if total <= 0:
        return 0
    return (200 * completed + total) // (2 * total)


class ProgressRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def insert_event_once(
        self,
        *,
        enrollment_id: int,
        module_id: int,
        event_type: str,
    ) -> None:
        stmt = (
            pg_insert(ProgressEvent)
            .values(
                enrollment_id=enrollment_id,
                module_id=module_id,
                event_type=event_type,
            )
            .on_conflict_do_nothing(
                constraint="uq_progress_events_enrollment_module_type"
            )
        )
        self.db.execute(stmt)
        self.db.flush()

    def get_active_path_item(
        self, path_id: int, module_id: int
    ) -> LearnerPathItem | None:
        stmt = select(LearnerPathItem).where(
            LearnerPathItem.path_id == path_id,
            LearnerPathItem.module_id == module_id,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def are_all_non_skipped_completed(
        self, enrollment_id: int, path_id: int
    ) -> bool:
        """True when every non-skipped item in path_id has a completed event."""
        stmt = (
            select(LearnerPathItem.id)
            .outerjoin(
                ProgressEvent,
                (ProgressEvent.enrollment_id == enrollment_id)
                & (ProgressEvent.module_id == LearnerPathItem.module_id)
                & (ProgressEvent.event_type == "completed"),
            )
            .where(
                LearnerPathItem.path_id == path_id,
                LearnerPathItem.is_skipped.is_(False),
                ProgressEvent.id.is_(None),
            )
            .limit(1)
        )
        return self.db.execute(stmt).scalar_one_or_none() is None

    def get_completion_percents_for_enrollments(
        self, enrollment_ids: list[int]
    ) -> dict[int, int]:
        if not enrollment_ids:
            return {}
        stmt = (
            select(
                LearnerPath.enrollment_id,
                func.count(LearnerPathItem.id).label("total_count"),
                func.count(ProgressEvent.id).label("completed_count"),
            )
            .join(LearnerPathItem, LearnerPathItem.path_id == LearnerPath.id)
            .outerjoin(
                ProgressEvent,
                (ProgressEvent.enrollment_id == LearnerPath.enrollment_id)
                & (ProgressEvent.module_id == LearnerPathItem.module_id)
                & (ProgressEvent.event_type == "completed"),
            )
            .where(
                LearnerPath.enrollment_id.in_(enrollment_ids),
                LearnerPath.is_active.is_(True),
                LearnerPathItem.is_skipped.is_(False),
            )
            .group_by(LearnerPath.enrollment_id)
        )
        rows = self.db.execute(stmt).all()
        return {
            int(row.enrollment_id): compute_completion_percent(
                int(row.completed_count), int(row.total_count)
            )
            for row in rows
        }

    def get_progress_summary(self, enrollment: Enrollment) -> dict | None:
        # Query 1: active path id
        path_id = self.db.execute(
            select(LearnerPath.id).where(
                LearnerPath.enrollment_id == enrollment.id,
                LearnerPath.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if path_id is None:
            return None

        # Query 2: non-skipped items ordered by position + published module quiz metadata
        item_rows = self.db.execute(
            select(
                LearnerPathItem.module_id,
                LearnerPathItem.position,
                Module.title,
                Module.skill_tag,
                Assessment.id.label("quiz_id"),
                Assessment.pass_percent,
            )
            .join(Module, Module.id == LearnerPathItem.module_id)
            .outerjoin(
                Assessment,
                (Assessment.module_id == Module.id)
                & (Assessment.ass_type == "module_quiz")
                & (Assessment.status == "published"),
            )
            .where(
                LearnerPathItem.path_id == path_id,
                LearnerPathItem.is_skipped.is_(False),
            )
            .order_by(LearnerPathItem.position.asc())
        ).all()

        # Query 3: all progress events for this enrollment
        event_rows = self.db.execute(
            select(
                ProgressEvent.module_id,
                ProgressEvent.event_type,
                ProgressEvent.occurred_at,
            ).where(ProgressEvent.enrollment_id == enrollment.id)
        ).all()

        events_by_module: dict[int, dict[str, object]] = {}
        for ev in event_rows:
            mod_events = events_by_module.setdefault(int(ev.module_id), {})
            mod_events[ev.event_type] = ev.occurred_at

        # Query 4: passed quiz ids for this enrollment
        passed_quiz_ids = set(
            self.db.execute(
                select(AssessmentAttempt.assessment_id)
                .where(
                    AssessmentAttempt.enrollment_id == enrollment.id,
                    AssessmentAttempt.passed.is_(True),
                )
                .distinct()
            )
            .scalars()
            .all()
        )

        items: list[dict] = []
        completed_count = 0
        next_module_id: int | None = None

        for row in item_rows:
            mod_id = int(row.module_id)
            mod_events = events_by_module.get(mod_id, {})
            started_at = mod_events.get("started")
            completed_at = mod_events.get("completed")

            if completed_at is not None:
                item_status = "completed"
                completed_count += 1
            elif started_at is not None:
                item_status = "in_progress"
                if next_module_id is None:
                    next_module_id = mod_id
            else:
                item_status = "not_started"
                if next_module_id is None:
                    next_module_id = mod_id

            has_quiz = row.quiz_id is not None
            if not has_quiz or row.pass_percent is None:
                quiz_passed = None
            else:
                quiz_passed = int(row.quiz_id) in passed_quiz_ids

            items.append(
                {
                    "module_id": mod_id,
                    "position": int(row.position),
                    "title": row.title,
                    "skill_tag": row.skill_tag,
                    "status": item_status,
                    "started_at": started_at,
                    "completed_at": completed_at,
                    "has_quiz": has_quiz,
                    "quiz_passed": quiz_passed,
                }
            )

        total_count = len(items)
        return {
            "enrollment_id": enrollment.id,
            "status": enrollment.status,
            "completion_percent": compute_completion_percent(
                completed_count, total_count
            ),
            "completed_count": completed_count,
            "total_count": total_count,
            "next_module_id": next_module_id,
            "last_activity_at": enrollment.last_activity_at,
            "items": items,
        }
