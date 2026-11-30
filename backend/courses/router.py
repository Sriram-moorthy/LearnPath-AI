"""Course and module routes (admin only)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.auth.dependencies import CurrentUser, require_admin
from backend.courses.schemas import (
    CourseDetailResponse,
    CourseListResponse,
    CourseResponse,
    CreateCourseRequest,
    CreateModuleRequest,
    ModuleResponse,
    ModuleWithQuizResponse,
    ReorderModulesRequest,
    UpdateCourseRequest,
    UpdateModuleRequest,
)
from backend.courses.service import CourseError, CourseService, ModuleService
from backend.db import get_db_session

router = APIRouter(prefix="/courses", tags=["courses"])


def _error_response(exc: CourseError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@router.post("", response_model=CourseResponse, status_code=status.HTTP_201_CREATED)
def create_course(
    payload: CreateCourseRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = CourseService(db)
    try:
        return service.create_course(
            organization_id=current_user.organization_id,
            created_by=current_user.id,
            payload=payload,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.get("", response_model=CourseListResponse)
def list_courses(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    status_filter: Literal["draft", "published", "archived"] | None = Query(
        default=None, alias="status"
    ),
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = CourseService(db)
    return service.list_courses(
        organization_id=current_user.organization_id,
        page=page,
        page_size=page_size,
        status=status_filter,
    )


@router.get("/{course_id}", response_model=CourseDetailResponse)
def get_course(
    course_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = CourseService(db)
    try:
        return service.get_course_detail(
            course_id=course_id,
            organization_id=current_user.organization_id,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.patch("/{course_id}", response_model=CourseResponse)
def update_course(
    course_id: int,
    payload: UpdateCourseRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = CourseService(db)
    try:
        return service.update_course(
            course_id=course_id,
            organization_id=current_user.organization_id,
            payload=payload,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.post("/{course_id}/publish", response_model=CourseResponse)
def publish_course(
    course_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = CourseService(db)
    try:
        return service.publish_course(
            course_id=course_id,
            organization_id=current_user.organization_id,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.post("/{course_id}/archive", status_code=status.HTTP_204_NO_CONTENT)
def archive_course(
    course_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = CourseService(db)
    try:
        service.archive_course(
            course_id=course_id,
            organization_id=current_user.organization_id,
        )
    except CourseError as exc:
        return _error_response(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{course_id}/modules",
    response_model=ModuleResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_module(
    course_id: int,
    payload: CreateModuleRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = ModuleService(db)
    try:
        return service.create_module(
            course_id=course_id,
            organization_id=current_user.organization_id,
            payload=payload,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.get("/{course_id}/modules", response_model=list[ModuleWithQuizResponse])
def list_modules(
    course_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = ModuleService(db)
    try:
        return service.list_modules(
            course_id=course_id,
            organization_id=current_user.organization_id,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.put("/{course_id}/modules/order", response_model=list[ModuleResponse])
def reorder_modules(
    course_id: int,
    payload: ReorderModulesRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = ModuleService(db)
    try:
        return service.reorder_modules(
            course_id=course_id,
            organization_id=current_user.organization_id,
            module_ids=payload.module_ids,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.get("/{course_id}/modules/{module_id}", response_model=ModuleResponse)
def get_module(
    course_id: int,
    module_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = ModuleService(db)
    try:
        return service.get_module(
            course_id=course_id,
            module_id=module_id,
            organization_id=current_user.organization_id,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.patch("/{course_id}/modules/{module_id}", response_model=ModuleResponse)
def update_module(
    course_id: int,
    module_id: int,
    payload: UpdateModuleRequest,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = ModuleService(db)
    try:
        return service.update_module(
            course_id=course_id,
            module_id=module_id,
            organization_id=current_user.organization_id,
            payload=payload,
        )
    except CourseError as exc:
        return _error_response(exc)


@router.delete(
    "/{course_id}/modules/{module_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def archive_module(
    course_id: int,
    module_id: int,
    db: Session = Depends(get_db_session),
    current_user: CurrentUser = Depends(require_admin),
):
    service = ModuleService(db)
    try:
        service.archive_module(
            course_id=course_id,
            module_id=module_id,
            organization_id=current_user.organization_id,
        )
    except CourseError as exc:
        return _error_response(exc)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
