"""Learner routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.auth.dependencies import CurrentUser, require_learner
from backend.db import get_db_session
from backend.learner.schemas import (
    EnrollResponse,
    EnrollmentDetail,
    EnrollmentListResponse,
    LearnerCourseDetail,
    LearnerCourseListResponse,
    OnboardingAssessmentResponse,
    OnboardingResultResponse,
    SubmitOnboardingRequest,
)
from backend.learner.service import LearnerError, LearnerService

router = APIRouter(prefix="/learner", tags=["learner"])


def _error_response(exc: LearnerError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.get("/courses", response_model=LearnerCourseListResponse)
def list_courses(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_learner),
):
    service = LearnerService(db)
    return service.list_courses(
        organization_id=current_user.organization_id,
        user_id=current_user.id,
        page=page,
        page_size=page_size,
    )


@router.get("/courses/{course_id}", response_model=LearnerCourseDetail)
def get_course(
    course_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_learner),
):
    service = LearnerService(db)
    try:
        return service.get_course_detail(
            course_id=course_id,
            organization_id=current_user.organization_id,
            user_id=current_user.id,
        )
    except LearnerError as exc:
        return _error_response(exc)


@router.post(
    "/courses/{course_id}/enroll",
    response_model=EnrollResponse,
    status_code=status.HTTP_201_CREATED,
)
def enroll(
    course_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_learner),
):
    service = LearnerService(db)
    try:
        return service.enroll(
            course_id=course_id,
            organization_id=current_user.organization_id,
            user_id=current_user.id,
        )
    except LearnerError as exc:
        return _error_response(exc)


@router.get("/enrollments", response_model=EnrollmentListResponse)
def list_enrollments(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_learner),
):
    service = LearnerService(db)
    return service.list_enrollments(
        user_id=current_user.id,
        organization_id=current_user.organization_id,
        page=page,
        page_size=page_size,
    )


@router.get("/enrollments/{enrollment_id}", response_model=EnrollmentDetail)
def get_enrollment(
    enrollment_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_learner),
):
    service = LearnerService(db)
    try:
        return service.get_enrollment(
            enrollment_id=enrollment_id,
            user_id=current_user.id,
            organization_id=current_user.organization_id,
        )
    except LearnerError as exc:
        return _error_response(exc)


@router.get(
    "/enrollments/{enrollment_id}/onboarding-assessment",
    response_model=OnboardingAssessmentResponse,
)
def get_onboarding_assessment(
    enrollment_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_learner),
):
    service = LearnerService(db)
    try:
        return service.get_onboarding_assessment(
            enrollment_id=enrollment_id,
            user_id=current_user.id,
            organization_id=current_user.organization_id,
        )
    except LearnerError as exc:
        return _error_response(exc)


@router.post(
    "/enrollments/{enrollment_id}/onboarding-assessment/submit",
    response_model=OnboardingResultResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_onboarding(
    enrollment_id: int,
    request: SubmitOnboardingRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_learner),
):
    service = LearnerService(db)
    try:
        return service.submit_onboarding(
            enrollment_id=enrollment_id,
            user_id=current_user.id,
            organization_id=current_user.organization_id,
            request=request,
        )
    except LearnerError as exc:
        return _error_response(exc)


@router.get(
    "/enrollments/{enrollment_id}/onboarding-result",
    response_model=OnboardingResultResponse,
)
def get_onboarding_result(
    enrollment_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_learner),
):
    service = LearnerService(db)
    try:
        return service.get_onboarding_result(
            enrollment_id=enrollment_id,
            user_id=current_user.id,
            organization_id=current_user.organization_id,
        )
    except LearnerError as exc:
        return _error_response(exc)
