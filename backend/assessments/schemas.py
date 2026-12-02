"""Assessment and question request/response schemas."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class GenerateQuizRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_count: int | None = Field(default=None, ge=3, le=10)


class GenerateOnboardingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    questions_per_skill: int | None = Field(default=None, ge=1, le=5)


class UpdateAssessmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=2, max_length=255)
    pass_percent: int | None = Field(default=None, ge=0, le=100)


class QuestionOptionSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    key: str = Field(min_length=1, max_length=10)
    text: str = Field(min_length=1, max_length=500)


class CreateQuestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_text: str = Field(min_length=5, max_length=1000)
    options: list[QuestionOptionSchema] = Field(min_length=2, max_length=6)
    correct_option: str = Field(min_length=1, max_length=10)
    skill_tag: str | None = None
    points: int = Field(default=1, ge=1)


class UpdateQuestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question_text: str | None = Field(default=None, min_length=5, max_length=1000)
    options: list[QuestionOptionSchema] | None = Field(default=None, min_length=2, max_length=6)
    correct_option: str | None = Field(default=None, min_length=1, max_length=10)
    skill_tag: str | None = None
    points: int | None = Field(default=None, ge=1)


class QuestionResponse(BaseModel):
    id: int
    assessment_id: int
    question_text: str
    options: list[dict[str, str]]
    correct_option: str
    skill_tag: str
    points: int
    created_at: datetime


class AssessmentResponse(BaseModel):
    id: int
    course_id: int
    module_id: int | None
    ass_type: str
    title: str
    status: str
    pass_percent: int | None
    llm_model: str | None
    generated_at: datetime | None
    created_at: datetime


class AssessmentDetailResponse(AssessmentResponse):
    questions: list[QuestionResponse]
