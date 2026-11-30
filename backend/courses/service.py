"""Course and module service."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backend.courses.schemas import (
    CreateCourseRequest,
    CreateModuleRequest,
    UpdateCourseRequest,
    UpdateModuleRequest,
)
from backend.models.course import Course
from backend.models.module import Module
from backend.repositories.course_repository import CourseRepository
from backend.repositories.module_repository import ModuleRepository
from backend.services.tenancy import get_course_for_admin, get_module_for_admin


class CourseError(Exception):
    def __init__(self, status_code: int, detail: str | dict) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(str(detail))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def normalize_skill_tag(raw: str) -> str:
    normalized = re.sub(r"\s+", " ", raw.strip().lower())
    if not normalized or len(normalized) > 100:
        raise CourseError(422, "skill_tag must be between 1 and 100 characters after normalization")
    return normalized


def _course_to_dict(course: Course) -> dict:
    return {
        "id": course.id,
        "organization_id": course.organization_id,
        "created_by": course.created_by,
        "title": course.title,
        "description": course.description,
        "status": course.status,
        "created_at": course.created_at,
        "updated_at": course.updated_at,
    }


def _module_to_dict(module: Module) -> dict:
    return {
        "id": module.id,
        "course_id": module.course_id,
        "title": module.title,
        "description": module.description,
        "content_type": module.content_type,
        "video_url": module.content_url,
        "transcript": module.content_text,
        "duration_minutes": module.duration_minutes,
        "difficulty": module.difficulty,
        "skill_tag": module.skill_tag,
        "order_index": module.order_index,
        "created_at": module.created_at,
        "updated_at": module.updated_at,
    }


class CourseService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.course_repo = CourseRepository(db)
        self.module_repo = ModuleRepository(db)

    def _compute_publish_issues(
        self,
        course_id: int,
        modules: list[Module] | None = None,
        onboarding: dict | None = None,
        *,
        onboarding_loaded: bool = False,
    ) -> list[str]:
        issues: list[str] = []
        if modules is None:
            modules = self.module_repo.list_for_course(course_id)
        if not onboarding_loaded:
            onboarding = self.course_repo.get_onboarding_summary(course_id)

        if not modules:
            issues.append("Course must have at least one module.")

        if onboarding is None:
            issues.append("Course must have an onboarding assessment.")
        else:
            if onboarding["status"] != "published":
                issues.append("Onboarding assessment must be published.")
            if onboarding["question_count"] == 0:
                issues.append("Onboarding assessment must have at least one question.")

        if modules and onboarding is not None and onboarding["question_count"] > 0:
            question_tags = self.course_repo.get_onboarding_question_skill_tags(onboarding["id"])
            module_tags = {m.skill_tag for m in modules}
            for tag in sorted(module_tags - question_tags):
                issues.append(f"Onboarding assessment is missing a question for skill tag '{tag}'.")

        return issues

    def create_course(
        self,
        *,
        organization_id: int,
        created_by: int,
        payload: CreateCourseRequest,
    ) -> dict:
        try:
            course = self.course_repo.create(
                organization_id=organization_id,
                created_by=created_by,
                title=payload.title,
                description=payload.description,
            )
            self.db.commit()
            self.db.refresh(course)
            return _course_to_dict(course)
        except Exception:
            self.db.rollback()
            raise

    def list_courses(
        self,
        *,
        organization_id: int,
        page: int,
        page_size: int,
        status: str | None,
    ) -> dict:
        rows, total = self.course_repo.list_for_org(
            organization_id=organization_id,
            page=page,
            page_size=page_size,
            status=status,
        )
        items = [
            {**_course_to_dict(course), "module_count": module_count}
            for course, module_count in rows
        ]
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }

    def get_course_detail(self, *, course_id: int, organization_id: int) -> dict:
        course = get_course_for_admin(self.db, course_id, organization_id)
        modules = self.module_repo.list_for_course(course.id)
        quiz_summaries = self.module_repo.get_quiz_summaries_for_course(course.id)
        onboarding = self.course_repo.get_onboarding_summary(course.id)
        issues = self._compute_publish_issues(
            course.id,
            modules=modules,
            onboarding=onboarding,
            onboarding_loaded=True,
        )
        return {
            **_course_to_dict(course),
            "modules": [
                {**_module_to_dict(m), "quiz": quiz_summaries.get(m.id)}
                for m in modules
            ],
            "onboarding_assessment": onboarding,
            "publish_issues": issues,
        }

    def update_course(
        self,
        *,
        course_id: int,
        organization_id: int,
        payload: UpdateCourseRequest,
    ) -> dict:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise CourseError(409, "Archived course cannot be modified")

            fields = payload.model_fields_set
            if "title" in fields:
                if payload.title is None:
                    raise CourseError(422, "title cannot be null")
                course.title = payload.title
            if "description" in fields:
                course.description = payload.description
            if fields:
                course.updated_at = _utcnow()

            self.db.commit()
            self.db.refresh(course)
            return _course_to_dict(course)
        except Exception:
            self.db.rollback()
            raise

    def publish_course(self, *, course_id: int, organization_id: int) -> dict:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status != "draft":
                raise CourseError(409, f"Course is already {course.status}")

            issues = self._compute_publish_issues(course.id)
            if issues:
                raise CourseError(
                    422,
                    {"message": "Course is not ready to publish", "issues": issues},
                )

            course.status = "published"
            course.updated_at = _utcnow()
            self.db.commit()
            self.db.refresh(course)
            return _course_to_dict(course)
        except Exception:
            self.db.rollback()
            raise

    def archive_course(self, *, course_id: int, organization_id: int) -> None:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise CourseError(409, "Course is already archived")

            course.status = "archived"
            course.updated_at = _utcnow()
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise


class ModuleService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.module_repo = ModuleRepository(db)

    def create_module(
        self,
        *,
        course_id: int,
        organization_id: int,
        payload: CreateModuleRequest,
    ) -> dict:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise CourseError(409, "Cannot add modules to an archived course")

            normalized_tag = normalize_skill_tag(payload.skill_tag)
            next_order = self.module_repo.get_max_order_index(course.id) + 1
            module = self.module_repo.create(
                course_id=course.id,
                title=payload.title,
                description=payload.description,
                content_url=str(payload.video_url),
                content_text=payload.transcript,
                duration_minutes=payload.duration_minutes,
                difficulty=payload.difficulty,
                skill_tag=normalized_tag,
                order_index=next_order,
            )
            self.db.commit()
            self.db.refresh(module)
            return _module_to_dict(module)
        except Exception:
            self.db.rollback()
            raise

    def list_modules(self, *, course_id: int, organization_id: int) -> list[dict]:
        course = get_course_for_admin(self.db, course_id, organization_id)
        modules = self.module_repo.list_for_course(course.id)
        quiz_summaries = self.module_repo.get_quiz_summaries_for_course(course.id)
        return [
            {**_module_to_dict(m), "quiz": quiz_summaries.get(m.id)}
            for m in modules
        ]

    def get_module(
        self,
        *,
        course_id: int,
        module_id: int,
        organization_id: int,
    ) -> dict:
        module = get_module_for_admin(self.db, course_id, module_id, organization_id)
        return _module_to_dict(module)

    def update_module(
        self,
        *,
        course_id: int,
        module_id: int,
        organization_id: int,
        payload: UpdateModuleRequest,
    ) -> dict:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise CourseError(409, "Cannot modify modules of an archived course")

            module = get_module_for_admin(self.db, course_id, module_id, organization_id)
            fields = payload.model_fields_set

            for required_field in ("title", "description", "video_url", "difficulty", "skill_tag"):
                if required_field in fields and getattr(payload, required_field) is None:
                    raise CourseError(422, f"{required_field} cannot be null")

            if "skill_tag" in fields:
                if course.status != "draft":
                    raise CourseError(
                        409,
                        "Cannot change skill_tag after course is published",
                    )
                module.skill_tag = normalize_skill_tag(payload.skill_tag)  # type: ignore[arg-type]

            if "title" in fields:
                module.title = payload.title  # type: ignore[assignment]
            if "description" in fields:
                module.description = payload.description
            if "video_url" in fields:
                module.content_url = str(payload.video_url)
            if "difficulty" in fields:
                module.difficulty = payload.difficulty  # type: ignore[assignment]
            if "duration_minutes" in fields:
                module.duration_minutes = payload.duration_minutes
            if "transcript" in fields:
                module.content_text = payload.transcript

            if fields:
                module.updated_at = _utcnow()

            self.db.commit()
            self.db.refresh(module)
            return _module_to_dict(module)
        except Exception:
            self.db.rollback()
            raise

    def archive_module(
        self,
        *,
        course_id: int,
        module_id: int,
        organization_id: int,
    ) -> None:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise CourseError(409, "Cannot archive modules of an archived course")

            module = get_module_for_admin(self.db, course_id, module_id, organization_id)
            now = _utcnow()
            module.archived_at = now
            module.updated_at = now
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def reorder_modules(
        self,
        *,
        course_id: int,
        organization_id: int,
        module_ids: list[int],
    ) -> list[dict]:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise CourseError(409, "Cannot reorder modules of an archived course")

            active_modules = self.module_repo.list_for_course(course.id)
            active_by_id = {m.id: m for m in active_modules}

            if len(module_ids) != len(set(module_ids)):
                raise CourseError(422, "module_ids must not contain duplicates")
            if set(module_ids) != set(active_by_id.keys()):
                raise CourseError(
                    422,
                    "module_ids must contain exactly the course's non-archived module IDs",
                )

            start_index = self.module_repo.get_max_order_index(course.id) + 1
            now = _utcnow()
            ordered_modules: list[Module] = []
            for offset, mod_id in enumerate(module_ids):
                mod = active_by_id[mod_id]
                mod.order_index = start_index + offset
                mod.updated_at = now
                ordered_modules.append(mod)

            self.db.commit()
            for mod in ordered_modules:
                self.db.refresh(mod)
            return [_module_to_dict(m) for m in ordered_modules]
        except Exception:
            self.db.rollback()
            raise
