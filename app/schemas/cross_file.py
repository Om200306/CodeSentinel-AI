from typing import Any, Literal

from pydantic import BaseModel, Field

CrossFileFindingType = Literal[
    "signature_mismatch",
    "return_contract_mismatch",
    "schema_contract_mismatch",
    "config_mismatch",
    "missing_error_handling",
    "cross_file_security",
    "cross_file_bug",
]


class CrossFileFinding(BaseModel):
    finding_type: CrossFileFindingType
    category: Literal["bug", "security", "quality", "architecture"]
    severity: Literal["critical", "high", "medium", "low", "info"]
    confidence: float = Field(ge=0.0, le=1.0)
    title: str
    description: str
    file_path: str
    line: int | None = None
    related_files: list[str] = Field(default_factory=list)
    related_line: int | None = None
    symbol: str | None = None
    evidence: str
    recommendation: str
    source: str = "cross_file_ast"

    def to_finding_dict(self) -> dict[str, Any]:
        """Convert to Phase 5/10 finding dictionary compatible with DB and frontend."""
        mapped_category = (
            "quality" if self.category == "architecture" else self.category
        )
        return {
            "category": mapped_category,
            "severity": self.severity,
            "confidence": self.confidence,
            "title": self.title,
            "description": self.description,
            "file_path": self.file_path,
            "line": self.line,
            "evidence": self.evidence,
            "recommendation": self.recommendation,
            "source": self.source,
            "finding_type": self.finding_type,
            "related_files": list(self.related_files),
            "related_line": self.related_line,
            "symbol": self.symbol,
        }


class CodebaseRecommendation(BaseModel):
    title: str
    category: Literal[
        "reuse_existing",
        "naming_convention",
        "architecture_alignment",
        "pattern_consistency",
    ]
    file_path: str
    affected_files: list[str] = Field(default_factory=list)
    existing_components: list[str] = Field(default_factory=list)
    rationale: str
    evidence: str
    recommendation: str


class CodebaseConventions(BaseModel):
    architectural_pattern: str
    naming_conventions: dict[str, str] = Field(default_factory=dict)
    reusable_components: list[dict[str, Any]] = Field(default_factory=list)
    shared_utilities: list[str] = Field(default_factory=list)
    service_singletons: list[str] = Field(default_factory=list)


class CrossFileAnalysisResult(BaseModel):
    cross_file_findings: list[CrossFileFinding] = Field(default_factory=list)
    conventions: CodebaseConventions
    codebase_recommendations: list[CodebaseRecommendation] = Field(default_factory=list)
    analyzed_relationships: int = 0
