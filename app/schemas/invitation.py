from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.validators import validate_github_slug


class CreateInvitationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["developer", "viewer"]
    github_username: str | None = Field(default=None, min_length=1, max_length=100)
    email: str | None = Field(default=None, min_length=3, max_length=255)

    @field_validator("github_username")
    @classmethod
    def _validate_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_github_slug(value.lstrip("@"), "github_username")

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@", 1)[-1] or " " in cleaned:
            raise ValueError("Invalid email address.")
        return cleaned

    @model_validator(mode="after")
    def _require_recipient(self) -> "CreateInvitationRequest":
        if not self.github_username and not self.email:
            raise ValueError("Provide either 'github_username' or 'email'.")
        return self


class InvitationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    repository_id: int
    role: str
    invited_github_username: str | None = None
    invited_github_user_id: int | None = None
    invited_email: str | None = None
    status: str
    invited_by_user_id: int | None = None
    accepted_by_user_id: int | None = None
    expires_at: datetime
    accepted_at: datetime | None = None
    created_at: datetime
    invitation_url: str | None = None
    email_dispatched: bool = False


class PaginatedInvitationsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[InvitationResponse]


class InvitationPreviewResponse(BaseModel):
    id: int
    organization_id: int
    organization_name: str
    repository_id: int
    repository_full_name: str
    role: str
    invited_github_username: str | None = None
    invited_email: str | None = None
    status: str
    expires_at: datetime
    can_accept: bool = False
    identity_match_reason: str | None = None


class InvitationAcceptResponse(BaseModel):
    accepted: bool
    invitation_id: int
    organization_id: int
    repository_id: int
    role: str
    accepted_at: datetime
