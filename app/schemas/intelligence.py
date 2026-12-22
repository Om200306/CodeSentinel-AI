from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.agent import SourceFile
from app.schemas.cross_file import CodebaseConventions
from app.schemas.repository_context import RepositoryContext
from app.schemas.validators import (
    validate_branch_name,
    validate_github_slug,
    validate_repo_full_name,
)
from app.services.rag_service import RetrievedCodeChunk


class RepositoryContextRequest(BaseModel):
    repository_id: int | None = None
    owner: str | None = Field(default=None, min_length=1, max_length=255)
    repo_name: str | None = Field(default=None, min_length=1, max_length=255)
    branch: str = Field(default="main", min_length=1, max_length=255)
    repository: str = Field(default="local/repository", min_length=1, max_length=500)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str | None) -> str | None:
        return validate_github_slug(value, "owner") if value is not None else None

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str | None) -> str | None:
        return validate_github_slug(value, "repo_name") if value is not None else None

    @field_validator("branch")
    @classmethod
    def _validate_branch(cls, value: str) -> str:
        return validate_branch_name(value)

    @field_validator("repository")
    @classmethod
    def _validate_repository(cls, value: str) -> str:
        return validate_repo_full_name(value)
    commit_sha: str = Field(default="HEAD", min_length=1, max_length=64)
    files: list[SourceFile] | None = Field(default=None, max_length=200)
    index_for_rag: bool = False

    @model_validator(mode="after")
    def _require_source(self) -> "RepositoryContextRequest":
        if not self.files and not (self.owner and self.repo_name):
            raise ValueError("Provide either 'files' or both 'owner' and 'repo_name'.")
        return self


class SemanticSearchRequest(BaseModel):
    repository_id: int | None = None
    repository_name: str | None = Field(default=None, min_length=1, max_length=500)
    branch: str = Field(default="main", min_length=1, max_length=255)
    commit_sha: str = Field(min_length=1, max_length=64)
    query: str = Field(min_length=2, max_length=500)
    focus_files: list[str] | None = Field(default=None, max_length=20)
    top_k: int = Field(default=8, ge=1, le=25)
    files: list[SourceFile] | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _require_repo_target(self) -> "SemanticSearchRequest":
        if self.repository_id is None and not self.repository_name:
            raise ValueError("Provide either 'repository_id' or 'repository_name'.")
        return self


class SemanticSearchResponse(BaseModel):
    repository_name: str
    commit_sha: str
    query: str
    total: int
    results: list[RetrievedCodeChunk]


class CrossFileReviewRequest(BaseModel):
    repository_id: int | None = None
    owner: str | None = Field(default=None, min_length=1, max_length=255)
    repo_name: str | None = Field(default=None, min_length=1, max_length=255)
    branch: str = Field(default="main", min_length=1, max_length=255)
    repository: str = Field(default="local/repository", min_length=1, max_length=500)

    @field_validator("owner")
    @classmethod
    def _validate_owner(cls, value: str | None) -> str | None:
        return validate_github_slug(value, "owner") if value is not None else None

    @field_validator("repo_name")
    @classmethod
    def _validate_repo(cls, value: str | None) -> str | None:
        return validate_github_slug(value, "repo_name") if value is not None else None

    @field_validator("branch")
    @classmethod
    def _validate_branch(cls, value: str) -> str:
        return validate_branch_name(value)

    @field_validator("repository")
    @classmethod
    def _validate_repository(cls, value: str) -> str:
        return validate_repo_full_name(value)
    commit_sha: str = Field(default="HEAD", min_length=1, max_length=64)
    files: list[SourceFile] | None = Field(default=None, max_length=200)
    focus_files: list[str] | None = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def _require_source(self) -> "CrossFileReviewRequest":
        if not self.files and not (self.owner and self.repo_name):
            raise ValueError("Provide either 'files' or both 'owner' and 'repo_name'.")
        return self


class MultiAgentReviewRequest(BaseModel):
    files: list[SourceFile] = Field(min_length=1, max_length=50)
    focus_files: list[str] | None = Field(default=None, max_length=50)
    repository: str = Field(default="local/repository", min_length=1, max_length=500)
    branch: str = Field(default="main", min_length=1, max_length=255)
    commit_sha: str = Field(default="HEAD", min_length=1, max_length=64)
    repository_id: int | None = None
    use_llm: bool = True


class RepositoryArchitectureResponse(BaseModel):
    repository_id: int
    full_name: str
    branch: str
    commit_sha: str
    languages: dict[str, int]
    frameworks: list[str]
    key_directories: list[str]
    entry_points: list[str]
    components: dict[str, list[str]]
    architecture_summary: str
    conventions: CodebaseConventions
    dependency_edges_count: int
    context: RepositoryContext
