"""Auth request/response schemas."""

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RegisterOrganizationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_name: str = Field(min_length=2, max_length=255)
    user_name: str = Field(min_length=2, max_length=255)
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class InvitationInfoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1)


class AcceptInviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=1)
    password: str = Field(min_length=1, max_length=128)


class UserResponse(BaseModel):
    id: int
    user_name: str
    email: str
    role: str
    organization_id: int


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserResponse


class MeResponse(BaseModel):
    id: int
    user_name: str
    email: str
    role: str
    organization_id: int


class InvitationInfoResponse(BaseModel):
    user_name: str
    email: str
    organization_name: str


class DetailResponse(BaseModel):
    detail: str
