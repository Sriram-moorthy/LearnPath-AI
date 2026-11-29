"""Invitation request/response schemas."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class CreateInvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_name: str = Field(min_length=2, max_length=255)
    email: EmailStr
    job_title: str | None = Field(default=None, max_length=255)


class InvitationResponse(BaseModel):
    id: int
    user_name: str
    email: str
    role: str
    job_title: str | None
    status: str
    expires_at: datetime
    sent_at: datetime | None
    created_at: datetime


class InvitationListResponse(BaseModel):
    items: list[InvitationResponse]
    total: int
    page: int
    page_size: int
