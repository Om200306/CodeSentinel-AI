from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.validators import validate_branch_name, validate_github_slug


class RepositoryRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=255)
    repo_name: str = Field(min_length=1, max_length=255)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        return validate_github_slug(value, "owner")

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str) -> str:
        return validate_github_slug(value, "repo_name")


class SourceCodeResource(BaseModel):
    owner: str = Field(min_length=1, max_length=255)
    repo_name: str = Field(min_length=1, max_length=255)
    branch: str = Field(default="main", min_length=1, max_length=255)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        return validate_github_slug(value, "owner")

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str) -> str:
        return validate_github_slug(value, "repo_name")

    @field_validator("branch")
    @classmethod
    def _validate_branch(cls, value: str) -> str:
        return validate_branch_name(value)


class PullRequestListRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=255)
    repo_name: str = Field(min_length=1, max_length=255)
    state: Literal["open", "closed", "all"] = "open"
    limit: int = Field(default=20, ge=1, le=100)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        return validate_github_slug(value, "owner")

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str) -> str:
        return validate_github_slug(value, "repo_name")


class GitHubPullRequestSummary(BaseModel):
    github_repo_id: int
    number: int
    title: str
    state: str
    base_branch: str
    head_branch: str
    head_sha: str
    html_url: str
    reviewed: bool = False
    pull_request_id: int | None = None
    latest_review_id: int | None = None
    latest_review_status: str | None = None
