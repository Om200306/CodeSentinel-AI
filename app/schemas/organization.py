import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_ORG_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,98}[a-z0-9])?$")
_RESERVED_SLUGS: frozenset[str] = frozenset(
    {"admin", "api", "auth", "system", "internal", "webhooks", "health", "ready", "metrics"}
)


def validate_org_slug(value: str) -> str:
    """Validate and normalize an organization URL slug."""
    cleaned = value.strip().lower()
    if (
        "--" in cleaned
        or not _ORG_SLUG_RE.match(cleaned)
        or cleaned in _RESERVED_SLUGS
    ):
        raise ValueError(
            "Organization slug must be 3-100 lowercase alphanumeric characters or single hyphens and cannot be reserved."
        )
    return cleaned


class OrganizationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=200)
    slug: str = Field(min_length=3, max_length=100)
    settings: dict[str, Any] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Organization name must be at least 2 characters.")
        return cleaned

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        return validate_org_slug(value)


class OrganizationUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=200)
    settings: dict[str, Any] | None = None

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Organization name must be at least 2 characters.")
        return cleaned


class OrganizationStatusUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["active", "suspended"]


class OrganizationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    slug: str
    status: str
    created_by_user_id: int
    settings: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class OrganizationDetailResponse(OrganizationResponse):
    my_org_role: str
    accessible_repository_count: int = 0
    member_count: int = 0


class UserOrganizationItem(OrganizationResponse):
    my_org_role: str
    accessible_repository_count: int = 0


class PaginatedOrganizationsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[OrganizationResponse]


class PaginatedUserOrganizationsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[UserOrganizationItem]


class OrganizationMemberItem(BaseModel):
    id: int
    organization_id: int
    user_id: int
    username: str
    email: str | None = None
    avatar_url: str | None = None
    role: str
    status: str
    joined_at: datetime


class PaginatedOrgMembersResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[OrganizationMemberItem]


class OrganizationRepositoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    owner_user_id: int | None = None
    github_repo_id: int
    name: str
    full_name: str
    html_url: str
    is_private: bool = False
    memory_enabled: bool = True
    status: str
    my_role: str
    created_at: datetime
    updated_at: datetime


class PaginatedOrgRepositoriesResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[OrganizationRepositoryItem]
