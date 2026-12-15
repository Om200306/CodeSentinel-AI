from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.validators import validate_github_slug, validate_safe_file_path


class PRReviewRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=255)
    repo_name: str = Field(min_length=1, max_length=255)
    pull_number: int = Field(gt=0)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        return validate_github_slug(value, "owner")

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str) -> str:
        return validate_github_slug(value, "repo_name")


class PRChangedFile(BaseModel):
    filename: str
    status: str
    additions: int
    deletions: int
    changes: int
    patch: str | None = None


class PRReviewComment(BaseModel):
    file_path: str = Field(min_length=1, max_length=1000)

    @field_validator("file_path")
    @classmethod
    def _validate_file_path(cls, value: str) -> str:
        return validate_safe_file_path(value)
    line: int = Field(gt=0)
    side: Literal["RIGHT"] = "RIGHT"
    severity: str
    title: str
    body: str = Field(min_length=1, max_length=65536)
    suggestion: str | None = None


class PRReviewResponse(BaseModel):
    owner: str
    repo_name: str
    pull_number: int
    title: str
    state: str
    base_branch: str
    head_branch: str
    changed_files: list[PRChangedFile]
    review_comments: list[PRReviewComment] = []


class PRReviewApprovalRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=255)
    repo_name: str = Field(min_length=1, max_length=255)
    pull_number: int = Field(gt=0)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str) -> str:
        return validate_github_slug(value, "owner")

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str) -> str:
        return validate_github_slug(value, "repo_name")

    event: Literal[
        "COMMENT",
        "APPROVE",
        "REQUEST_CHANGES"
    ]

    body: str = Field(
        min_length=1,
        max_length=65536
    )

    comments: list[PRReviewComment] = Field(
        default_factory=list,
        max_length=100
    )

    head_sha: str = Field(min_length=7, max_length=64)
    db_review_id: int | None = None


class PRReviewPublishResponse(BaseModel):
    review_id: int
    review_url: str
    state: str
    submitted_at: str | None = None
    db_review_id: int | None = None
    db_status: str | None = None