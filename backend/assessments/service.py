"""Assessment and question service."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.assessments.schemas import (
    CreateQuestionRequest,
    QuestionOptionSchema,
    UpdateAssessmentRequest,
    UpdateQuestionRequest,
)
from backend.core.config import get_settings
from backend.llm.client import (
    LLMClient,
    LLMInvalidOutputError,
    LLMNotConfiguredError,
    LLMProviderError,
    LLMUnavailableError,
)
from backend.llm.generators import generate_module_quiz, generate_onboarding_assessment
from backend.models.assessment import Assessment
from backend.models.question import Question
from backend.repositories.assessment_repository import AssessmentRepository
from backend.repositories.module_repository import ModuleRepository
from backend.repositories.question_repository import QuestionRepository
from backend.services.tenancy import (
    get_assessment_for_admin,
    get_course_for_admin,
    get_module_for_admin,
    get_question_for_admin,
)


class AssessmentError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_skill_tag(raw: str) -> str:
    normalized = re.sub(r"\s+", " ", raw.strip().lower())
    if not normalized or len(normalized) > 100:
        raise AssessmentError(
            422, "skill_tag must be between 1 and 100 characters after normalization"
        )
    return normalized


def _question_to_dict(q: Question) -> dict:
    return {
        "id": q.id,
        "assessment_id": q.assessment_id,
        "question_text": q.question_text,
        "options": q.options,
        "correct_option": q.correct_option,
        "skill_tag": q.skill_tag,
        "points": q.points,
        "created_at": q.created_at,
    }


def _assessment_to_dict(a: Assessment) -> dict:
    return {
        "id": a.id,
        "course_id": a.course_id,
        "module_id": a.module_id,
        "ass_type": a.ass_type,
        "title": a.title,
        "status": a.status,
        "pass_percent": a.pass_percent,
        "llm_model": a.llm_model,
        "generated_at": a.generated_at,
        "created_at": a.created_at,
    }


def _assessment_detail_dict(a: Assessment, questions: list[Question]) -> dict:
    return {
        **_assessment_to_dict(a),
        "questions": [_question_to_dict(q) for q in questions],
    }


def _validate_options_and_correct(
    options: list[dict[str, str]],
    correct_option: str,
) -> None:
    if len(options) < 2 or len(options) > 6:
        raise AssessmentError(422, "options must contain between 2 and 6 items")

    seen_keys: set[str] = set()
    seen_texts: set[str] = set()
    for opt in options:
        key = opt["key"].strip()
        text = opt["text"].strip()
        if not key or len(key) > 10:
            raise AssessmentError(422, "Option key must be 1 to 10 characters")
        if not text or len(text) > 500:
            raise AssessmentError(422, "Option text must be 1 to 500 characters")
        if key in seen_keys:
            raise AssessmentError(422, "Option keys must be unique")
        seen_keys.add(key)

        text_lower = text.lower()
        if text_lower in seen_texts:
            raise AssessmentError(422, "Option texts must be unique ignoring case")
        seen_texts.add(text_lower)

    if correct_option not in seen_keys:
        raise AssessmentError(422, "correct_option must equal one of the option keys")


def _options_to_dicts(options: list[QuestionOptionSchema]) -> list[dict[str, str]]:
    return [{"key": o.key, "text": o.text} for o in options]


class AssessmentService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.assessment_repo = AssessmentRepository(db)
        self.module_repo = ModuleRepository(db)
        self.question_repo = QuestionRepository(db)

    def create_empty_module_quiz(
        self,
        *,
        course_id: int,
        module_id: int,
        organization_id: int,
    ) -> dict:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise AssessmentError(409, "Cannot create quiz for an archived course")
            module = get_module_for_admin(self.db, course_id, module_id, organization_id)
            if self.assessment_repo.get_module_quiz(module.id) is not None:
                raise AssessmentError(409, "Module already has a quiz")

            assessment = self.assessment_repo.create(
                course_id=course.id,
                module_id=module.id,
                ass_type="module_quiz",
                title=f"{module.title} Quiz",
                pass_percent=None,
                llm_model=None,
            )
            self.db.commit()
            self.db.refresh(assessment)
            return _assessment_detail_dict(assessment, [])
        except IntegrityError:
            self.db.rollback()
            raise AssessmentError(409, "Module already has a quiz") from None
        except Exception:
            self.db.rollback()
            raise

    def create_empty_onboarding(
        self,
        *,
        course_id: int,
        organization_id: int,
    ) -> dict:
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise AssessmentError(
                    409, "Cannot create onboarding assessment for an archived course"
                )
            if self.assessment_repo.get_onboarding(course.id) is not None:
                raise AssessmentError(409, "Course already has an onboarding assessment")

            assessment = self.assessment_repo.create(
                course_id=course.id,
                module_id=None,
                ass_type="onboarding",
                title=f"{course.title} Onboarding Assessment",
                pass_percent=None,
                llm_model=None,
            )
            self.db.commit()
            self.db.refresh(assessment)
            return _assessment_detail_dict(assessment, [])
        except IntegrityError:
            self.db.rollback()
            raise AssessmentError(
                409, "Course already has an onboarding assessment"
            ) from None
        except Exception:
            self.db.rollback()
            raise

    def get_module_quiz(
        self,
        *,
        course_id: int,
        module_id: int,
        organization_id: int,
    ) -> dict:
        module = get_module_for_admin(self.db, course_id, module_id, organization_id)
        assessment = self.assessment_repo.get_module_quiz(module.id)
        if assessment is None:
            raise AssessmentError(404, "Module quiz not found")
        questions = self.question_repo.list_for_assessment(assessment.id)
        return _assessment_detail_dict(assessment, questions)

    def get_onboarding(
        self,
        *,
        course_id: int,
        organization_id: int,
    ) -> dict:
        course = get_course_for_admin(self.db, course_id, organization_id)
        assessment = self.assessment_repo.get_onboarding(course.id)
        if assessment is None:
            raise AssessmentError(404, "Onboarding assessment not found")
        questions = self.question_repo.list_for_assessment(assessment.id)
        return _assessment_detail_dict(assessment, questions)

    def generate_module_quiz(
        self,
        *,
        course_id: int,
        module_id: int,
        organization_id: int,
        question_count: int | None,
        llm_client: LLMClient,
    ) -> tuple[dict, int]:
        settings = get_settings()
        count = (
            question_count
            if question_count is not None
            else settings.quiz_default_question_count
        )

        # Read phase: gather inputs and release DB transaction before calling LLM
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise AssessmentError(409, "Cannot generate quiz for an archived course")
            module = get_module_for_admin(self.db, course_id, module_id, organization_id)
            existing = self.assessment_repo.get_module_quiz(module.id)
            if existing is not None and existing.status == "published":
                raise AssessmentError(
                    409,
                    "A published assessment cannot be regenerated. Unpublish it first.",
                )

            course_title = course.title
            module_title = module.title
            module_description = module.description or module.title
            difficulty = module.difficulty
            skill_tag = module.skill_tag
            transcript = module.content_text
            existing_id = existing.id if existing is not None else None
        finally:
            self.db.rollback()

        # LLM phase: no DB transaction open
        try:
            gen_result = generate_module_quiz(
                llm_client,
                course_title=course_title,
                module_title=module_title,
                module_description=module_description,
                difficulty=difficulty,
                skill_tag=skill_tag,
                transcript=transcript,
                question_count=count,
            )
        except LLMNotConfiguredError:
            raise AssessmentError(503, "AI generation is not configured") from None
        except LLMUnavailableError:
            raise AssessmentError(503, "AI service is temporarily unavailable") from None
        except (LLMProviderError, LLMInvalidOutputError):
            raise AssessmentError(
                502,
                "The AI service could not generate a valid assessment. "
                "Please try again, or write the questions by hand.",
            ) from None

        # Write phase: new transaction
        try:
            now = _utcnow()
            question_dicts = [
                {
                    "question_text": q.question_text,
                    "options": q.options,
                    "correct_option": q.correct_option,
                    "skill_tag": q.skill_tag,
                    "points": q.points,
                }
                for q in gen_result.questions
            ]
            if existing_id is None:
                assessment = self.assessment_repo.create(
                    course_id=course_id,
                    module_id=module_id,
                    ass_type="module_quiz",
                    title=f"{module_title} Quiz",
                    pass_percent=None,
                    llm_model=gen_result.llm_model,
                    generated_at=now,
                )
                status_code = 201
            else:
                assessment = self.assessment_repo.get_by_id_for_org(
                    existing_id, organization_id
                )
                if assessment is None:
                    raise AssessmentError(404, "Assessment not found")
                if assessment.status == "published":
                    raise AssessmentError(
                        409,
                        "A published assessment cannot be regenerated. Unpublish it first.",
                    )
                self.question_repo.delete_for_assessment(assessment.id)
                assessment.llm_model = gen_result.llm_model
                assessment.generated_at = now
                status_code = 200

            questions = self.question_repo.bulk_create(assessment.id, question_dicts)
            self.db.commit()
            self.db.refresh(assessment)
            for q in questions:
                self.db.refresh(q)
            return _assessment_detail_dict(assessment, questions), status_code
        except IntegrityError:
            self.db.rollback()
            raise AssessmentError(409, "Module already has a quiz") from None
        except Exception:
            self.db.rollback()
            raise

    def generate_onboarding(
        self,
        *,
        course_id: int,
        organization_id: int,
        questions_per_skill: int | None,
        llm_client: LLMClient,
    ) -> tuple[dict, int]:
        settings = get_settings()
        per_skill = (
            questions_per_skill
            if questions_per_skill is not None
            else settings.onboarding_default_questions_per_skill
        )

        # Read phase: gather inputs and release DB transaction before calling LLM
        try:
            course = get_course_for_admin(self.db, course_id, organization_id)
            if course.status == "archived":
                raise AssessmentError(
                    409, "Cannot generate onboarding assessment for an archived course"
                )
            modules = self.module_repo.list_for_course(course.id)
            if not modules:
                raise AssessmentError(
                    409, "Course must have at least one non-archived module"
                )
            existing = self.assessment_repo.get_onboarding(course.id)
            if existing is not None and existing.status == "published":
                raise AssessmentError(
                    409,
                    "A published assessment cannot be regenerated. Unpublish it first.",
                )

            skill_modules: dict[str, list[tuple[str, str]]] = {}
            for m in modules:
                skill_modules.setdefault(m.skill_tag, []).append(
                    (m.title, m.difficulty)
                )

            if len(skill_modules) * per_skill > 50:
                raise AssessmentError(
                    422,
                    "Number of distinct skill tags times questions_per_skill must be at most 50",
                )

            course_title = course.title
            existing_id = existing.id if existing is not None else None
        finally:
            self.db.rollback()

        # LLM phase: no DB transaction open
        try:
            gen_result = generate_onboarding_assessment(
                llm_client,
                course_title=course_title,
                skill_modules=skill_modules,
                questions_per_skill=per_skill,
            )
        except LLMNotConfiguredError:
            raise AssessmentError(503, "AI generation is not configured") from None
        except LLMUnavailableError:
            raise AssessmentError(503, "AI service is temporarily unavailable") from None
        except (LLMProviderError, LLMInvalidOutputError):
            raise AssessmentError(
                502,
                "The AI service could not generate a valid assessment. "
                "Please try again, or write the questions by hand.",
            ) from None

        # Write phase: new transaction
        try:
            now = _utcnow()
            question_dicts = [
                {
                    "question_text": q.question_text,
                    "options": q.options,
                    "correct_option": q.correct_option,
                    "skill_tag": q.skill_tag,
                    "points": q.points,
                }
                for q in gen_result.questions
            ]
            if existing_id is None:
                assessment = self.assessment_repo.create(
                    course_id=course_id,
                    module_id=None,
                    ass_type="onboarding",
                    title=f"{course_title} Onboarding Assessment",
                    pass_percent=None,
                    llm_model=gen_result.llm_model,
                    generated_at=now,
                )
                status_code = 201
            else:
                assessment = self.assessment_repo.get_by_id_for_org(
                    existing_id, organization_id
                )
                if assessment is None:
                    raise AssessmentError(404, "Assessment not found")
                if assessment.status == "published":
                    raise AssessmentError(
                        409,
                        "A published assessment cannot be regenerated. Unpublish it first.",
                    )
                self.question_repo.delete_for_assessment(assessment.id)
                assessment.llm_model = gen_result.llm_model
                assessment.generated_at = now
                status_code = 200

            questions = self.question_repo.bulk_create(assessment.id, question_dicts)
            self.db.commit()
            self.db.refresh(assessment)
            for q in questions:
                self.db.refresh(q)
            return _assessment_detail_dict(assessment, questions), status_code
        except IntegrityError:
            self.db.rollback()
            raise AssessmentError(
                409, "Course already has an onboarding assessment"
            ) from None
        except Exception:
            self.db.rollback()
            raise

    def get_assessment(self, *, assessment_id: int, organization_id: int) -> dict:
        assessment = get_assessment_for_admin(self.db, assessment_id, organization_id)
        questions = self.question_repo.list_for_assessment(assessment.id)
        return _assessment_detail_dict(assessment, questions)

    def update_assessment(
        self,
        *,
        assessment_id: int,
        organization_id: int,
        payload: UpdateAssessmentRequest,
    ) -> dict:
        try:
            assessment = get_assessment_for_admin(
                self.db, assessment_id, organization_id
            )
            if assessment.status == "published":
                raise AssessmentError(409, "Published assessment cannot be modified")

            fields = payload.model_fields_set
            if "title" in fields:
                if payload.title is None:
                    raise AssessmentError(422, "title cannot be null")
                assessment.title = payload.title
            if "pass_percent" in fields:
                if assessment.ass_type != "module_quiz":
                    raise AssessmentError(
                        422, "pass_percent is only valid for module_quiz"
                    )
                assessment.pass_percent = payload.pass_percent

            self.db.commit()
            self.db.refresh(assessment)
            return _assessment_to_dict(assessment)
        except Exception:
            self.db.rollback()
            raise

    def publish_assessment(
        self,
        *,
        assessment_id: int,
        organization_id: int,
    ) -> dict:
        try:
            assessment = get_assessment_for_admin(
                self.db, assessment_id, organization_id
            )
            if assessment.status == "published":
                raise AssessmentError(409, "Assessment is already published")
            if self.question_repo.count_for_assessment(assessment.id) == 0:
                raise AssessmentError(
                    422, "Assessment must have at least one question to publish"
                )

            assessment.status = "published"
            self.db.commit()
            self.db.refresh(assessment)
            return _assessment_to_dict(assessment)
        except Exception:
            self.db.rollback()
            raise

    def unpublish_assessment(
        self,
        *,
        assessment_id: int,
        organization_id: int,
    ) -> dict:
        try:
            assessment = get_assessment_for_admin(
                self.db, assessment_id, organization_id
            )
            if assessment.status != "published":
                raise AssessmentError(409, "Assessment is not published")
            if self.assessment_repo.has_attempts(assessment.id):
                raise AssessmentError(
                    409, "Cannot unpublish an assessment that has attempts"
                )

            assessment.status = "draft"
            self.db.commit()
            self.db.refresh(assessment)
            return _assessment_to_dict(assessment)
        except Exception:
            self.db.rollback()
            raise

    def _resolve_question_skill_tag(
        self,
        assessment: Assessment,
        raw_skill_tag: str | None,
    ) -> str:
        if assessment.ass_type == "module_quiz":
            assert assessment.module_id is not None
            module = self.module_repo.get_by_id_for_course(
                assessment.module_id, assessment.course_id, include_archived=True
            )
            assert module is not None
            if raw_skill_tag is not None:
                normalized = _normalize_skill_tag(raw_skill_tag)
                if normalized != module.skill_tag:
                    raise AssessmentError(
                        422,
                        "skill_tag must match the module's skill_tag",
                    )
            return module.skill_tag

        # Onboarding assessment
        if raw_skill_tag is None:
            raise AssessmentError(
                422, "skill_tag is required for onboarding questions"
            )
        normalized = _normalize_skill_tag(raw_skill_tag)
        allowed_tags = set(self.module_repo.get_distinct_skill_tags(assessment.course_id))
        if normalized not in allowed_tags:
            raise AssessmentError(
                422,
                "skill_tag must match one of the course's non-archived module skill tags",
            )
        return normalized

    def add_question(
        self,
        *,
        assessment_id: int,
        organization_id: int,
        payload: CreateQuestionRequest,
    ) -> dict:
        try:
            assessment = get_assessment_for_admin(
                self.db, assessment_id, organization_id
            )
            if assessment.status == "published":
                raise AssessmentError(
                    409, "Cannot add questions to a published assessment"
                )

            option_dicts = _options_to_dicts(payload.options)
            _validate_options_and_correct(option_dicts, payload.correct_option)
            skill_tag = self._resolve_question_skill_tag(
                assessment, payload.skill_tag
            )

            question = self.question_repo.create(
                assessment_id=assessment.id,
                question_text=payload.question_text,
                options=option_dicts,
                correct_option=payload.correct_option,
                skill_tag=skill_tag,
                points=payload.points,
            )
            self.db.commit()
            self.db.refresh(question)
            return _question_to_dict(question)
        except Exception:
            self.db.rollback()
            raise

    def update_question(
        self,
        *,
        question_id: int,
        organization_id: int,
        payload: UpdateQuestionRequest,
    ) -> dict:
        try:
            question, assessment = get_question_for_admin(
                self.db, question_id, organization_id
            )
            if assessment.status == "published":
                raise AssessmentError(
                    409, "Cannot modify questions of a published assessment"
                )

            fields = payload.model_fields_set
            for non_null in ("question_text", "options", "correct_option", "points"):
                if non_null in fields and getattr(payload, non_null) is None:
                    raise AssessmentError(422, f"{non_null} cannot be null")

            new_options = (
                _options_to_dicts(payload.options)
                if "options" in fields and payload.options is not None
                else question.options
            )
            new_correct = (
                payload.correct_option
                if "correct_option" in fields and payload.correct_option is not None
                else question.correct_option
            )
            if "options" in fields or "correct_option" in fields:
                _validate_options_and_correct(new_options, new_correct)

            if "skill_tag" in fields:
                if assessment.ass_type == "onboarding" and payload.skill_tag is None:
                    raise AssessmentError(
                        422, "skill_tag cannot be null for onboarding questions"
                    )
                question.skill_tag = self._resolve_question_skill_tag(
                    assessment, payload.skill_tag
                )

            if "question_text" in fields:
                question.question_text = payload.question_text  # type: ignore[assignment]
            if "options" in fields:
                question.options = new_options
            if "correct_option" in fields:
                question.correct_option = new_correct
            if "points" in fields:
                question.points = payload.points  # type: ignore[assignment]

            self.db.commit()
            self.db.refresh(question)
            return _question_to_dict(question)
        except Exception:
            self.db.rollback()
            raise

    def delete_question(
        self,
        *,
        question_id: int,
        organization_id: int,
    ) -> None:
        try:
            question, assessment = get_question_for_admin(
                self.db, question_id, organization_id
            )
            if assessment.status == "published":
                raise AssessmentError(
                    409, "Cannot delete questions from a published assessment"
                )
            self.question_repo.delete(question)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
