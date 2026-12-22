from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.validators import validate_safe_file_path


def _require_non_empty_text(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


class AIReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal[
        "bug",
        "security",
        "performance",
        "quality",
    ]

    severity: Literal[
        "critical",
        "high",
        "medium",
        "low",
        "info",
    ]

    confidence: float = Field(
        ge=0,
        le=1,
    )

    title: str

    description: str

    file_path: str

    line: int | None = None

    evidence: str

    recommendation: str


class OptimizationSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str

    title: str

    explanation: str

    suggested_code: str | None = None


class GeneratedTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str

    framework: str

    test_name: str

    description: str

    test_code: str

    @field_validator("file_path", "framework", "test_name", "test_code")
    @classmethod
    def _validate_required_non_empty(cls, value: str, info) -> str:
        return _require_non_empty_text(value, info.field_name)


class AIReviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str

    findings: list[AIReviewFinding]

    optimization_suggestions: list[OptimizationSuggestion]

    overall_risk: Literal[
        "low",
        "medium",
        "high",
        "critical",
    ]


class TestGenerationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generated_tests: list[GeneratedTest]


class SourceFile(BaseModel):

    file_path: str = Field(min_length=1, max_length=1000)

    language: str = Field(min_length=1, max_length=50)

    content: str = Field(
        max_length=500_000,
    )

    @field_validator("file_path")
    @classmethod
    def _validate_file_path(cls, value: str) -> str:
        return validate_safe_file_path(value)


class AgentReviewRequest(BaseModel):

    repository_id: int | None = None
    files: list[SourceFile] = Field(
        min_length=1,
        max_length=25,
    )
