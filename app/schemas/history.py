from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class RepositoryHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    github_repo_id: int
    name: str
    full_name: str
    html_url: str
    created_at: datetime
    pull_request_count: int = 0


class PaginatedRepositoriesResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[RepositoryHistoryItem]


class PullRequestHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    repository_id: int
    number: int
    title: str
    state: str
    base_branch: str
    head_branch: str
    head_sha: str
    html_url: str
    created_at: datetime


class PaginatedPullRequestsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[PullRequestHistoryItem]


class ReviewHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    pull_request_id: int | None = None
    repository_id: int | None = None
    review_type: str = "pull_request"
    branch: str | None = None
    head_sha: str
    status: str
    overall_risk: str
    summary: str | None = None
    github_review_id: int | None = None
    github_review_url: str | None = None
    published_at: datetime | None = None
    created_at: datetime
    repository_full_name: str | None = None
    pull_request_number: int | None = None
    pull_request_title: str | None = None


class PaginatedReviewsResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[ReviewHistoryItem]


class FindingHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    tool: str | None = None
    rule_id: str | None = None
    file_path: str
    category: str
    severity: str
    title: str
    description: str
    line: int | None = None
    confidence: float | None = None
    recommendation: str | None = None


class ReviewCommentHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    file_path: str
    line: int
    severity: str
    body: str
    github_comment_id: int | None = None
    status: str


class TestExecutionHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    framework: str
    status: str
    duration_seconds: float | None = None
    results: dict[str, Any]
    created_at: datetime


class ReviewDetailResponse(BaseModel):
    id: int
    pull_request_id: int | None = None
    repository_id: int | None = None
    review_type: str = "pull_request"
    branch: str | None = None
    head_sha: str
    status: str
    overall_risk: str
    summary: str | None = None
    github_review_id: int | None = None
    github_review_url: str | None = None
    published_at: datetime | None = None
    created_at: datetime
    pull_request: PullRequestHistoryItem | None = None
    static_findings: list[FindingHistoryItem]
    ai_findings: list[FindingHistoryItem]
    review_comments: list[ReviewCommentHistoryItem]
    test_executions: list[TestExecutionHistoryItem]
    report: dict[str, Any]


class RecentReviewActivityItem(BaseModel):
    id: int
    review_type: str
    repository_id: int | None = None
    repository_full_name: str | None = None
    pull_request_id: int | None = None
    pull_request_number: int | None = None
    pull_request_title: str | None = None
    branch: str | None = None
    head_sha: str
    status: str
    overall_risk: str
    total_findings: int
    created_at: datetime


class DashboardSummaryResponse(BaseModel):
    total_repositories: int
    total_pull_requests: int
    total_reviews: int
    total_findings: int
    critical_high_findings: int
    severity_distribution: dict[str, int]
    passed_test_executions: int
    failed_test_executions: int
    skipped_test_executions: int
    recent_reviews: list[RecentReviewActivityItem]
