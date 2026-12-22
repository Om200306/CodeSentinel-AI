from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.validators import validate_safe_file_path


class CodeAnalysisRequest(BaseModel):
    code: str = Field(max_length=500_000)
    file_path: str = Field(min_length=1, max_length=1000)
    repository_id: int | None = None
    language: Literal[
        "python",
        "javascript",
        "typescript",
        "java",
        "go",
        "php",
        "rust",
        "ruby",
        "c",
        "c++",
        "c#",
        "kotlin",
    ]

    @field_validator("file_path")
    @classmethod
    def _validate_file_path(cls, value: str) -> str:
        return validate_safe_file_path(value)


class CodeFinding(BaseModel):
    tool: str
    rule_id: str
    serverity: str
    message: str
    file_path: str
    line: int | None = None
    column: int | None = None
    category: str = "code_quality"
    suggestion: str | None = None


class CodeAnalysisResponse(BaseModel):
    file_path: str
    language: str
    total_findings: int
    findings: list[CodeFinding]
