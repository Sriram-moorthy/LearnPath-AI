"""Tenancy lookup helpers for admin-scoped resources."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from backend.models.assessment import Assessment
from backend.models.course import Course
from backend.models.module import Module
from backend.models.question import Question
from backend.repositories.assessment_repository import AssessmentRepository
from backend.repositories.course_repository import CourseRepository
from backend.repositories.module_repository import ModuleRepository
from backend.repositories.question_repository import QuestionRepository


def get_course_for_admin(
    db: Session,
    course_id: int,
    organization_id: int,
) -> Course:
    course = CourseRepository(db).get_by_id_for_org(course_id, organization_id)
    if course is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Course not found",
        )
    return course


def get_module_for_admin(
    db: Session,
    course_id: int,
    module_id: int,
    organization_id: int,
    *,
    include_archived: bool = False,
) -> Module:
    get_course_for_admin(db, course_id, organization_id)
    module = ModuleRepository(db).get_by_id_for_course(
        module_id, course_id, include_archived=include_archived
    )
    if module is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Module not found",
        )
    return module


def get_assessment_for_admin(
    db: Session,
    assessment_id: int,
    organization_id: int,
) -> Assessment:
    assessment = AssessmentRepository(db).get_by_id_for_org(
        assessment_id, organization_id
    )
    if assessment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Assessment not found",
        )
    return assessment


def get_question_for_admin(
    db: Session,
    question_id: int,
    organization_id: int,
) -> tuple[Question, Assessment]:
    row = QuestionRepository(db).get_by_id_for_org(question_id, organization_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found",
        )
    return row
