"""Course and module request/response schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, UrlConstraints

HttpUrlStr = Annotated[
    AnyHttpUrl,
    UrlConstraints(max_length=2048, allowed_schemes=["http", "https"]),
]


class CreateCourseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=2, max_length=255)
    description: str | None = None


class UpdateCourseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=2, max_length=255)
    description: str | None = None


class CourseResponse(BaseModel):
    id: int
    organization_id: int
    created_by: int | None
    title: str
    description: str | None
    status: str
    created_at: datetime
    updated_at: datetime


class CourseListItemResponse(CourseResponse):
    module_count: int


class CourseListResponse(BaseModel):
    items: list[CourseListItemResponse]
    total: int
    page: int
    page_size: int


class AssessmentSummaryResponse(BaseModel):
    id: int
    status: str
    question_count: int


class CreateModuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=2, max_length=255)
    description: str = Field(min_length=10, max_length=2000)
    video_url: HttpUrlStr
    difficulty: Literal["beginner", "intermediate", "advanced"]
    skill_tag: str = Field(min_length=1)
    duration_minutes: int | None = Field(default=None, ge=1, le=1000)
    transcript: str | None = Field(default=None, max_length=50000)


class UpdateModuleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=2, max_length=255)
    description: str | None = Field(default=None, min_length=10, max_length=2000)
    video_url: HttpUrlStr | None = None
    difficulty: Literal["beginner", "intermediate", "advanced"] | None = None
    skill_tag: str | None = Field(default=None, min_length=1)
    duration_minutes: int | None = Field(default=None, ge=1, le=1000)
    transcript: str | None = Field(default=None, max_length=50000)


class ReorderModulesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    module_ids: list[int]


class ModuleResponse(BaseModel):
    id: int
    course_id: int
    title: str
    description: str | None
    content_type: str
    video_url: str | None
    transcript: str | None
    duration_minutes: int | None
    difficulty: str
    skill_tag: str
    order_index: int
    created_at: datetime
    updated_at: datetime


class ModuleWithQuizResponse(ModuleResponse):
    quiz: AssessmentSummaryResponse | None = None


class CourseDetailResponse(CourseResponse):
    modules: list[ModuleWithQuizResponse]
    onboarding_assessment: AssessmentSummaryResponse | None
    publish_issues: list[str]
