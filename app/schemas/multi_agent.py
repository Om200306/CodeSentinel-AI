from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AgentFinding(BaseModel):
    category: Literal["bug", "security", "performance", "quality", "architecture"]
    severity: Literal["critical", "high", "medium", "low", "info"]
    confidence: float = Field(ge=0.0, le=1.0)
    title: str
    description: str
    file_path: str
    line: int | None = None
    evidence: str
    recommendation: str
    agent_name: str = "coordinator"
    source: str = "ai"
    finding_type: str | None = None
    related_files: list[str] = Field(default_factory=list)
    related_line: int | None = None
    symbol: str | None = None
    is_recurring: bool = False
    recurrence_count: int = 1

    def to_finding_dict(self) -> dict[str, Any]:
        """Convert to Phase 5/10/12 compatible finding payload."""
        compat_category = (
            "quality" if self.category == "architecture" else self.category
        )
        return {
            "category": compat_category,
            "severity": self.severity,
            "confidence": self.confidence,
            "title": self.title,
            "description": self.description,
            "file_path": self.file_path,
            "line": self.line,
            "evidence": self.evidence,
            "recommendation": self.recommendation,
            "agent_name": self.agent_name,
            "source": self.source,
            "finding_type": self.finding_type,
            "related_files": list(self.related_files),
            "related_line": self.related_line,
            "symbol": self.symbol,
            "is_recurring": self.is_recurring,
            "recurrence_count": self.recurrence_count,
        }


class SpecializedLLMFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: Literal["bug", "security", "performance", "quality"]
    severity: Literal["critical", "high", "medium", "low", "info"]
    confidence: float = Field(ge=0, le=1)
    title: str
    description: str
    file_path: str
    line: int | None = None
    evidence: str
    recommendation: str


class SpecializedLLMOptimization(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str
    title: str
    explanation: str
    suggested_code: str | None = None


class SpecializedLLMAgentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    observations: list[str]
    optimization_suggestions: list[SpecializedLLMOptimization]
    findings: list[SpecializedLLMFinding]


class SpecializedAgentOutput(BaseModel):
    agent_name: str
    status: Literal["completed", "failed", "skipped"] = "completed"
    findings: list[dict[str, Any]] = Field(default_factory=list)
    optimization_suggestions: list[dict[str, Any]] = Field(default_factory=list)
    observations: list[str] = Field(default_factory=list)
    error: str | None = None
    duration_ms: float = 0.0
    token_usage: dict[str, int] = Field(default_factory=dict)
    tool_calls_count: int = 0
    provider: str | None = None
    model: str | None = None
    fallback_used: bool = False
    fallback_attempts: int = 0
    retry_count: int = 0
    repair_attempts: int = 0
    structured_output_failures: int = 0
    queue_wait_seconds: float = 0.0
    rate_limit_wait_seconds: float = 0.0
    skipped_files: list[dict[str, str]] = Field(default_factory=list)


class RemediationStep(BaseModel):
    priority: int
    severity: str
    category: str
    title: str
    file_path: str
    line: int | None = None
    rationale: str


class AgentTelemetryItem(BaseModel):
    agent_name: str
    status: str
    duration_ms: float
    finding_count: int
    token_usage: dict[str, int] = Field(default_factory=dict)
    error: str | None = None
    provider: str | None = None
    model: str | None = None
    fallback_used: bool = False
    fallback_attempts: int = 0
    retry_count: int = 0
    repair_attempts: int = 0
    structured_output_failures: int = 0
    queue_wait_seconds: float = 0.0
    rate_limit_wait_seconds: float = 0.0
