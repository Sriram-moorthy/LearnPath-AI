"""Assessment and question routes (admin only)."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from slowapi.util import get_remote_address
from sqlalchemy.orm import Session

from backend.assessments.schemas import (
    AssessmentDetailResponse,
    AssessmentResponse,
    CreateQuestionRequest,
    GenerateOnboardingRequest,
    GenerateQuizRequest,
    QuestionResponse,
    UpdateAssessmentRequest,
    UpdateQuestionRequest,
)
from backend.assessments.service import AssessmentError, AssessmentService
from backend.auth.dependencies import CurrentUser, require_admin
from backend.auth.router import limiter
from backend.auth.security import InvalidTokenError, decode_access_token
from backend.core.config import get_settings
from backend.db import get_db_session

router = APIRouter(tags=["assessments"])


def _generate_rate_limit() -> str:
    return get_settings().generate_rate_limit


def _generate_rate_limit_key(request: Request) -> str:
    auth_header = request.headers.get("authorization")
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            try:
                payload = decode_access_token(token)
                return f"user:{payload.user_id}"
            except InvalidTokenError:
                pass
    return f"ip:{get_remote_address(request)}"


def _error_response(exc: AssessmentError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post(
    "/courses/{course_id}/modules/{module_id}/quiz",
    response_model=AssessmentDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_empty_module_quiz(
    course_id: int,
    module_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.create_empty_module_quiz(
            course_id=course_id,
            module_id=module_id,
            organization_id=current_user.organization_id,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.post(
    "/courses/{course_id}/modules/{module_id}/quiz/generate",
    response_model=AssessmentDetailResponse,
)
@limiter.limit(_generate_rate_limit, key_func=_generate_rate_limit_key)
def generate_module_quiz_endpoint(
    course_id: int,
    module_id: int,
    request: Request,
    response: Response,
    payload: GenerateQuizRequest | None = Body(default=None),
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        result, code = service.generate_module_quiz(
            course_id=course_id,
            module_id=module_id,
            organization_id=current_user.organization_id,
            question_count=payload.question_count if payload else None,
            llm_client=request.app.state.llm_client,
        )
    except AssessmentError as exc:
        return _error_response(exc)
    response.status_code = code
    return result


@router.get(
    "/courses/{course_id}/modules/{module_id}/quiz",
    response_model=AssessmentDetailResponse,
)
def get_module_quiz(
    course_id: int,
    module_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.get_module_quiz(
            course_id=course_id,
            module_id=module_id,
            organization_id=current_user.organization_id,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.post(
    "/courses/{course_id}/onboarding-assessment",
    response_model=AssessmentDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_empty_onboarding(
    course_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.create_empty_onboarding(
            course_id=course_id,
            organization_id=current_user.organization_id,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.post(
    "/courses/{course_id}/onboarding-assessment/generate",
    response_model=AssessmentDetailResponse,
)
@limiter.limit(_generate_rate_limit, key_func=_generate_rate_limit_key)
def generate_onboarding_endpoint(
    course_id: int,
    request: Request,
    response: Response,
    payload: GenerateOnboardingRequest | None = Body(default=None),
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        result, code = service.generate_onboarding(
            course_id=course_id,
            organization_id=current_user.organization_id,
            questions_per_skill=payload.questions_per_skill if payload else None,
            llm_client=request.app.state.llm_client,
        )
    except AssessmentError as exc:
        return _error_response(exc)
    response.status_code = code
    return result


@router.get(
    "/courses/{course_id}/onboarding-assessment",
    response_model=AssessmentDetailResponse,
)
def get_onboarding(
    course_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.get_onboarding(
            course_id=course_id,
            organization_id=current_user.organization_id,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.get(
    "/assessments/{assessment_id}",
    response_model=AssessmentDetailResponse,
)
def get_assessment(
    assessment_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.get_assessment(
            assessment_id=assessment_id,
            organization_id=current_user.organization_id,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.patch(
    "/assessments/{assessment_id}",
    response_model=AssessmentResponse,
)
def update_assessment(
    assessment_id: int,
    payload: UpdateAssessmentRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.update_assessment(
            assessment_id=assessment_id,
            organization_id=current_user.organization_id,
            payload=payload,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.post(
    "/assessments/{assessment_id}/publish",
    response_model=AssessmentResponse,
)
def publish_assessment(
    assessment_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.publish_assessment(
            assessment_id=assessment_id,
            organization_id=current_user.organization_id,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.post(
    "/assessments/{assessment_id}/unpublish",
    response_model=AssessmentResponse,
)
def unpublish_assessment(
    assessment_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.unpublish_assessment(
            assessment_id=assessment_id,
            organization_id=current_user.organization_id,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.post(
    "/assessments/{assessment_id}/questions",
    response_model=QuestionResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_question(
    assessment_id: int,
    payload: CreateQuestionRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.add_question(
            assessment_id=assessment_id,
            organization_id=current_user.organization_id,
            payload=payload,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.patch(
    "/questions/{question_id}",
    response_model=QuestionResponse,
)
def update_question(
    question_id: int,
    payload: UpdateQuestionRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        return service.update_question(
            question_id=question_id,
            organization_id=current_user.organization_id,
            payload=payload,
        )
    except AssessmentError as exc:
        return _error_response(exc)


@router.delete(
    "/questions/{question_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_question(
    question_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = AssessmentService(db)
    try:
        service.delete_question(
            question_id=question_id,
            organization_id=current_user.organization_id,
        )
    except AssessmentError as exc:
        return _error_response(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
