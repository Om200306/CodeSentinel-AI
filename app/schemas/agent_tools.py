from pathlib import PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_FORBIDDEN_FILENAMES = {
    ".env",
    "id_rsa",
    "id_ed25519",
    "credentials.json",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
}
_FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".secret")


def validate_safe_repo_path(value: str) -> str:
    """Validate that a path is relative, traversal-free, and non-secret."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("file_path must be a non-empty string")
    cleaned = value.strip()
    if "\x00" in cleaned or "\\" in cleaned:
        raise ValueError("file_path contains forbidden characters")
    if cleaned.startswith(("/", "~")):
        raise ValueError("file_path must be relative to the repository root")

    posix = PurePosixPath(cleaned)
    if ".." in posix.parts:
        raise ValueError("path traversal ('..') is not allowed")

    lower_name = posix.name.lower()
    if (
        lower_name in _FORBIDDEN_FILENAMES
        or lower_name.startswith(".env.")
        or lower_name.endswith(_FORBIDDEN_SUFFIXES)
    ):
        raise ValueError("access to sensitive or secret files is forbidden")

    return posix.as_posix()


class SearchRepositoryFilesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pattern: str = Field(
        default="",
        max_length=120,
        description="Substring or glob-like filter on repository file paths",
    )
    limit: int = Field(default=25, ge=1, le=50)

    @field_validator("pattern")
    @classmethod
    def _no_traversal(cls, v: str) -> str:
        if "\x00" in v or ".." in v or "\\" in v:
            raise ValueError("invalid search pattern")
        return v.strip()


class ReadRepositoryFileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(..., min_length=1, max_length=300)
    start_line: int = Field(default=1, ge=1, le=50000)
    end_line: int | None = Field(default=None, ge=1, le=50000)

    @field_validator("file_path")
    @classmethod
    def _safe_path(cls, v: str) -> str:
        return validate_safe_repo_path(v)

    @model_validator(mode="after")
    def _valid_line_range(self) -> "ReadRepositoryFileInput":
        if self.end_line is not None and self.end_line < self.start_line:
            raise ValueError("end_line must be >= start_line")
        return self


class SearchFunctionDefinitionsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol_name: str = Field(..., min_length=1, max_length=120)
    limit: int = Field(default=20, ge=1, le=40)


class SearchClassDefinitionsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol_name: str = Field(..., min_length=1, max_length=120)
    limit: int = Field(default=20, ge=1, le=40)


class FindSymbolReferencesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol_name: str = Field(..., min_length=1, max_length=120)
    limit: int = Field(default=30, ge=1, le=50)


class InspectFileDependenciesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(..., min_length=1, max_length=300)
    depth: int = Field(default=1, ge=1, le=3)
    limit: int = Field(default=20, ge=1, le=40)

    @field_validator("file_path")
    @classmethod
    def _safe_path(cls, v: str) -> str:
        return validate_safe_repo_path(v)


class RetrieveCodeChunksInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=2, max_length=400)
    focus_files: list[str] | None = Field(default=None, max_length=10)
    top_k: int = Field(default=6, ge=1, le=12)

    @field_validator("focus_files")
    @classmethod
    def _safe_focus_files(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        return [validate_safe_repo_path(item) for item in v]


class GetPreviousReviewFindingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str | None = Field(default=None, max_length=300)
    limit: int = Field(default=20, ge=1, le=50)

    @field_validator("file_path")
    @classmethod
    def _safe_optional_path(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        return validate_safe_repo_path(v)


class GetRepositoryArchitectureInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolCallRecord(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    ok: bool
    duration_ms: float
    truncated: bool = False
    error: str | None = None
