"""Learner-facing request and response schemas."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class LearnerModuleItem(BaseModel):
    id: int
    title: str
    description: str | None
    difficulty: str
    skill_tag: str
    duration_minutes: int | None


class LearnerCourseListItem(BaseModel):
    id: int
    title: str
    description: str | None
    module_count: int
    enrollment_status: str | None
    enrollment_id: int | None


class LearnerCourseListResponse(BaseModel):
    items: list[LearnerCourseListItem]
    total: int
    page: int
    page_size: int


class LearnerCourseDetail(BaseModel):
    id: int
    title: str
    description: str | None
    enrollment_status: str | None
    enrollment_id: int | None
    modules: list[LearnerModuleItem]


class EnrollResponse(BaseModel):
    id: int
    course_id: int
    status: str
    enrolled_at: datetime


class EnrollmentListItem(BaseModel):
    id: int
    course_id: int
    course_title: str
    status: str
    enrolled_at: datetime
    last_activity_at: datetime
    onboarding_submitted: bool
    has_active_path: bool = False
    completion_percent: int | None = None


class EnrollmentListResponse(BaseModel):
    items: list[EnrollmentListItem]
    total: int
    page: int
    page_size: int


class EnrollmentDetail(EnrollmentListItem):
    onboarding_result: dict | None = None


# --- Assessment GET ---

class OnboardingOptionItem(BaseModel):
    key: str
    text: str


class OnboardingQuestionItem(BaseModel):
    id: int
    question_text: str
    options: list[OnboardingOptionItem]


class OnboardingAssessmentResponse(BaseModel):
    assessment_id: int
    title: str
    questions: list[OnboardingQuestionItem]


# --- Submit request ---

class SubmitAnswerItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_id: int
    selected_option: str | None = None


class SubmitOnboardingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: list[SubmitAnswerItem]


# --- Result ---

class OnboardingResultResponse(BaseModel):
    attempt_id: int
    assessment_id: int
    total_score: int
    skill_scores: dict[str, int]
    submitted_at: datetime


# --- Path ---

class PathItemResponse(BaseModel):
    module_id: int
    position: int | None
    is_skipped: bool
    reason: str | None
    title: str
    description: str | None
    difficulty: str
    skill_tag: str
    duration_minutes: int | None
    video_url: str | None


class PathResponse(BaseModel):
    path_id: int
    enrollment_id: int
    fallback_used: bool
    created_at: datetime
    items: list[PathItemResponse]


# --- Progress ---

class ProgressItemResponse(BaseModel):
    module_id: int
    position: int
    title: str
    skill_tag: str
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    has_quiz: bool
    quiz_passed: bool | None


class ProgressSummaryResponse(BaseModel):
    enrollment_id: int
    status: str
    completion_percent: int
    completed_count: int
    total_count: int
    next_module_id: int | None
    last_activity_at: datetime
    items: list[ProgressItemResponse]


# --- Module quiz ---

class ModuleQuizResponse(BaseModel):
    quiz_id: int
    title: str
    pass_percent: int | None
    attempts_count: int
    questions: list[OnboardingQuestionItem]


class SubmitQuizRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: list[SubmitAnswerItem]


class ModuleQuizAttemptResponse(BaseModel):
    attempt_id: int
    attempt_number: int
    total_score: int
    passed: bool | None
    pass_percent: int | None
