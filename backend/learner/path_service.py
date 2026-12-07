"""Path generation and retrieval service (three-step flow)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.core.config import get_settings
from backend.llm.client import LLMClient
from backend.llm.generators import ModuleInfo, generate_learning_path
from backend.models.enrollment import Enrollment
from backend.repositories.assessment_repository import AssessmentRepository
from backend.repositories.attempt_repository import AttemptRepository
from backend.repositories.course_repository import CourseRepository
from backend.repositories.module_repository import ModuleRepository
from backend.repositories.path_repository import PathRepository


class PathError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PathService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.course_repo = CourseRepository(db)
        self.module_repo = ModuleRepository(db)
        self.assessment_repo = AssessmentRepository(db)
        self.attempt_repo = AttemptRepository(db)
        self.path_repo = PathRepository(db)

    # ------------------------------------------------------------------
    # Generate
    # ------------------------------------------------------------------

    def generate_path(
        self,
        *,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
        llm_client: LLMClient,
    ) -> dict:
        # -------------------------------------------------------------------
        # Step 1: read transaction — lock enrollment, check preconditions
        # -------------------------------------------------------------------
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
            raise PathError(404, "Enrollment not found")

        course = self.course_repo.get_by_id_for_org(enrollment.course_id, organization_id)
        if course is None or course.status != "published":
            raise PathError(409, "Course is not published")

        assessment = self.assessment_repo.get_onboarding(enrollment.course_id)
        attempt = None
        if assessment is not None:
            attempt = self.attempt_repo.get_onboarding_attempt(enrollment.id, assessment.id)

        if attempt is None:
            raise PathError(409, "Submit the onboarding assessment first")

        if self.path_repo.has_active_path(enrollment.id):
            raise PathError(409, "Path already generated")

        if enrollment.status != "assessment_pending":
            raise PathError(409, "Enrollment is not in assessment_pending status")

        modules = self.module_repo.list_for_course(enrollment.course_id)
        if not modules:
            raise PathError(409, "Course has no modules")

        # Capture what we need before releasing the lock
        attempt_id = attempt.id
        skill_scores: dict[str, int] = dict(attempt.skill_scores)
        course_title = course.title
        modules_info = [
            ModuleInfo(
                id=m.id,
                title=m.title,
                description=m.description,
                difficulty=m.difficulty,
                skill_tag=m.skill_tag,
                duration_minutes=m.duration_minutes,
                order_index=m.order_index,
            )
            for m in modules
        ]

        self.db.commit()  # Release the FOR UPDATE lock before calling LLM

        # -------------------------------------------------------------------
        # Step 2: LLM call — no open transaction, no lock
        # -------------------------------------------------------------------
        gen_result = generate_learning_path(
            llm_client,
            skill_scores=skill_scores,
            modules=modules_info,
        )

        # -------------------------------------------------------------------
        # Step 3: write transaction — re-lock, re-check, write
        # -------------------------------------------------------------------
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
            raise PathError(404, "Enrollment not found")

        if self.path_repo.has_active_path(enrollment.id):
            raise PathError(409, "Path already generated")

        now = _utcnow()

        try:
            self.path_repo.deactivate_all_active_paths(enrollment.id)

            path = self.path_repo.create_path(
                enrollment_id=enrollment.id,
                attempt_id=attempt_id,
                fallback_used=gen_result.fallback_used,
                llm_model=gen_result.llm_model,
                latency_ms=gen_result.latency_ms,
                raw_response=gen_result.raw_response,
            )

            item_rows = [
                {
                    "module_id": item.module_id,
                    "position": item.position,
                    "is_skipped": item.is_skipped,
                    "reason": item.reason,
                }
                for item in gen_result.items
            ]
            self.path_repo.create_path_items(path.id, item_rows)

            if enrollment.status == "assessment_pending":
                enrollment.status = "active"

            enrollment.last_activity_at = now

            self.path_repo.insert_welcome_email_once(
                organization_id=enrollment.organization_id,
                user_id=enrollment.user_id,
                enrollment_id=enrollment.id,
                course_title=course_title,
                path_fallback=gen_result.fallback_used,
                now=now,
            )

            self.db.commit()
            self.db.refresh(path)
        except IntegrityError as exc:
            self.db.rollback()
            if "uq_learner_paths_one_active_per_enrollment" in str(exc.orig):
                raise PathError(409, "Path already generated") from exc
            raise
        except Exception:
            self.db.rollback()
            raise

        result = self.path_repo.get_active_path_with_items(enrollment.id)
        if result is None:
            raise PathError(500, "Path was saved but could not be retrieved")
        return result

    # ------------------------------------------------------------------
    # Get
    # ------------------------------------------------------------------

    def get_path(
        self,
        *,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
    ) -> dict:
        enrollment = self.db.execute(
            select(Enrollment).where(
                Enrollment.id == enrollment_id,
                Enrollment.user_id == user_id,
                Enrollment.organization_id == organization_id,
            )
        ).scalar_one_or_none()

        if enrollment is None:
            raise PathError(404, "Enrollment not found")

        result = self.path_repo.get_active_path_with_items(enrollment.id)
        if result is None:
            raise PathError(404, "No active path found")
        return result

    # ------------------------------------------------------------------
    # Regenerate
    # ------------------------------------------------------------------

    def regenerate_path(
        self,
        *,
        enrollment_id: int,
        user_id: int,
        organization_id: int,
        llm_client: LLMClient,
    ) -> dict:
        settings = get_settings()

        # -------------------------------------------------------------------
        # Step 1: read transaction — lock enrollment, check preconditions
        # -------------------------------------------------------------------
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
            raise PathError(404, "Enrollment not found")

        if enrollment.status != "active":
            raise PathError(409, "Enrollment is not in active status")

        active_path = self.path_repo.get_active_path(enrollment.id)
        if active_path is None:
            raise PathError(409, "No path to regenerate")

        if not active_path.fallback_used:
            raise PathError(409, "Your path is already personalized")

        path_count = self.path_repo.get_path_count(enrollment.id)
        regen_count = path_count - 1
        if regen_count >= settings.path_max_regenerations:
            raise PathError(409, f"Maximum regenerations ({settings.path_max_regenerations}) reached")

        active_path_id = active_path.id

        assessment = self.assessment_repo.get_onboarding(enrollment.course_id)
        attempt = None
        if assessment is not None:
            attempt = self.attempt_repo.get_onboarding_attempt(enrollment.id, assessment.id)
        if attempt is None:
            raise PathError(409, "No onboarding attempt found")

        modules = self.module_repo.list_for_course(enrollment.course_id)
        if not modules:
            raise PathError(409, "Course has no modules")

        attempt_id = attempt.id
        skill_scores: dict[str, int] = dict(attempt.skill_scores)
        modules_info = [
            ModuleInfo(
                id=m.id,
                title=m.title,
                description=m.description,
                difficulty=m.difficulty,
                skill_tag=m.skill_tag,
                duration_minutes=m.duration_minutes,
                order_index=m.order_index,
            )
            for m in modules
        ]

        self.db.commit()  # Release the FOR UPDATE lock before calling LLM

        # -------------------------------------------------------------------
        # Step 2: LLM call — no open transaction, no lock
        # If the LLM cannot produce a valid path, return error without saving
        # -------------------------------------------------------------------
        gen_result = generate_learning_path(
            llm_client,
            skill_scores=skill_scores,
            modules=modules_info,
        )

        if gen_result.fallback_used:
            msg = "Personalization is unavailable right now. Your current path is unchanged."
            if gen_result.llm_model is None:
                raise PathError(503, msg)
            raise PathError(502, msg)

        # -------------------------------------------------------------------
        # Step 3: write transaction — re-lock, verify same active path, write
        # -------------------------------------------------------------------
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
            raise PathError(404, "Enrollment not found")

        current_active = self.path_repo.get_active_path(enrollment.id)
        if current_active is None or current_active.id != active_path_id:
            raise PathError(409, "Path was changed concurrently")

        now = _utcnow()

        try:
            self.path_repo.deactivate_all_active_paths(enrollment.id)

            path = self.path_repo.create_path(
                enrollment_id=enrollment.id,
                attempt_id=attempt_id,
                fallback_used=False,
                llm_model=gen_result.llm_model,
                latency_ms=gen_result.latency_ms,
                raw_response=gen_result.raw_response,
            )

            item_rows = [
                {
                    "module_id": item.module_id,
                    "position": item.position,
                    "is_skipped": item.is_skipped,
                    "reason": item.reason,
                }
                for item in gen_result.items
            ]
            self.path_repo.create_path_items(path.id, item_rows)

            enrollment.last_activity_at = now
            # No status change, no welcome email

            self.db.commit()
            self.db.refresh(path)
        except IntegrityError as exc:
            self.db.rollback()
            if "uq_learner_paths_one_active_per_enrollment" in str(exc.orig):
                raise PathError(409, "Path was changed concurrently") from exc
            raise
        except Exception:
            self.db.rollback()
            raise

        result = self.path_repo.get_active_path_with_items(enrollment.id)
        if result is None:
            raise PathError(500, "Path was saved but could not be retrieved")
        return result
