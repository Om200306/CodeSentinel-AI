from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.validators import validate_github_slug


class RepositoryConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str = Field(min_length=1, max_length=255)
    repo_name: str = Field(min_length=1, max_length=255)
    initial_owner_user_id: int | None = Field(default=None, gt=0)
    initial_owner_github_username: str | None = Field(default=None, min_length=1, max_length=100)
    github_installation_id: int | None = Field(default=None, gt=0)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        return validate_github_slug(value, "owner")

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str) -> str:
        return validate_github_slug(value, "repo_name")


class AssignInitialOwnerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: int | None = Field(default=None, gt=0)
    github_username: str | None = Field(default=None, min_length=1, max_length=100)
    previous_owner_new_role: Literal["developer", "viewer"] = "developer"

    @model_validator(mode="after")
    def _require_target(self) -> "AssignInitialOwnerRequest":
        if self.user_id is None and not (self.github_username and self.github_username.strip()):
            raise ValueError("Provide either 'user_id' or 'github_username'.")
        return self


class RepositorySettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_enabled: bool | None = None
    allow_developer_pr_publish: bool | None = None
    auto_review_prs: bool | None = None


class RepositoryArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class TransferOwnershipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_owner_user_id: int = Field(gt=0)
    previous_owner_new_role: Literal["developer", "viewer"] = "developer"


class RepositoryMemberRoleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["developer", "viewer"]


class RepositoryDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    organization_name: str | None = None
    owner_user_id: int
    github_installation_id: int | None = None
    github_repo_id: int
    name: str
    full_name: str
    html_url: str
    is_private: bool = False
    memory_enabled: bool = True
    status: str
    settings: dict[str, Any] = Field(default_factory=dict)
    my_role: str
    created_at: datetime
    updated_at: datetime


class PaginatedAccessibleRepositoriesResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[RepositoryDetailResponse]


class RepositoryMemberItem(BaseModel):
    id: int
    organization_id: int
    repository_id: int
    user_id: int
    username: str
    email: str | None = None
    avatar_url: str | None = None
    role: str
    assigned_by_user_id: int | None = None
    created_at: datetime
    updated_at: datetime


class PaginatedRepoMembersResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[RepositoryMemberItem]


class OwnershipTransferResponse(BaseModel):
    repository_id: int
    organization_id: int
    previous_owner_user_id: int
    previous_owner_new_role: str
    new_owner_user_id: int
    transferred_at: datetime


class RemoveRepoMemberResponse(BaseModel):
    removed: bool
    repository_id: int
    user_id: int
