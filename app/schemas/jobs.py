from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.history import ReviewDetailResponse
from app.schemas.validators import validate_branch_name, validate_github_slug


class RepositoryReviewJobRequest(BaseModel):
    repository_id: int | None = None
    owner: str = Field(min_length=1, max_length=255)
    repo_name: str = Field(min_length=1, max_length=255)
    branch: str = Field(default="main", min_length=1, max_length=255)
    enable_multi_agent: bool = False
    generate_tests: bool = True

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


class PullRequestReviewJobRequest(BaseModel):
    repository_id: int | None = None
    owner: str = Field(min_length=1, max_length=255)
    repo_name: str = Field(min_length=1, max_length=255)
    pull_number: int = Field(gt=0)
    enable_multi_agent: bool = False
    generate_tests: bool = True

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        return validate_github_slug(value, "owner")

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str) -> str:
        return validate_github_slug(value, "repo_name")


class JobSubmissionResponse(BaseModel):
    job_id: str
    status: str
    message: str
    task_type: str
    deduplicated: bool = False


class JobStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    job_id: str = Field(validation_alias="task_id")
    task_type: str
    status: str
    current_stage: str | None = None
    progress: int | None = None
    error_message: str | None = None
    review_id: int | None = None
    repository_id: int | None = None
    pull_request_id: int | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None


class JobResultResponse(BaseModel):
    job_id: str
    task_type: str
    status: str
    current_stage: str | None = None
    progress: int | None = None
    message: str
    error_message: str | None = None
    review_id: int | None = None
    result: dict[str, Any] | None = None
    review: ReviewDetailResponse | None = None


class PaginatedJobsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[JobStatusResponse]
