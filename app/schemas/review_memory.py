from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ReviewMemoryStatus = Literal[
    "open",
    "recurring",
    "addressed",
    "dismissed",
    "accepted",
]


class ReviewMemoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    repository_id: int
    last_review_id: int | None = None
    fingerprint: str
    file_path: str
    category: str
    severity: str
    title: str
    description: str
    recommendation: str | None = None
    evidence_snippet: str | None = None
    line: int | None = None
    commit_sha: str | None = None
    status: str
    occurrence_count: int
    is_recurring: bool
    resolution_note: str | None = None
    first_seen_at: datetime
    last_seen_at: datetime
    updated_at: datetime


class RevalidatedMemoryItem(BaseModel):
    memory: ReviewMemoryItem
    relevance_score: float = 0.0
    revalidation_status: Literal[
        "reproduced_in_current_commit",
        "evidence_present_in_current_commit",
        "not_reproduced_in_current_commit",
        "file_not_in_diff",
    ]


class MemoryRevalidationSummary(BaseModel):
    repository_id: int
    memory_enabled: bool = True
    relevant_memories: list[RevalidatedMemoryItem] = Field(default_factory=list)
    recurring_issues: list[ReviewMemoryItem] = Field(default_factory=list)
    repeated_vulnerabilities: list[ReviewMemoryItem] = Field(default_factory=list)
    dismissed_fingerprints: list[str] = Field(default_factory=list)
    addressed_memories: list[ReviewMemoryItem] = Field(default_factory=list)
    still_present_in_current_commit: list[RevalidatedMemoryItem] = Field(
        default_factory=list
    )
    resolved_since_last_review: list[RevalidatedMemoryItem] = Field(
        default_factory=list
    )


class ReviewMemoryListResponse(BaseModel):
    repository_id: int
    full_name: str
    memory_enabled: bool
    total: int
    limit: int
    offset: int
    items: list[ReviewMemoryItem]


class ReviewMemoryStatusUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["open", "dismissed", "accepted", "addressed"]
    resolution_note: str | None = Field(default=None, max_length=1000)


class RepositoryMemorySettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_enabled: bool


class RepositoryMemorySettingsResponse(BaseModel):
    repository_id: int
    full_name: str
    memory_enabled: bool


class ClearMemoryResponse(BaseModel):
    repository_id: int
    deleted_count: int
    message: str
