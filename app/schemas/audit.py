from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AuditLogItem(BaseModel):
    """Single immutable audit log entry with redacted metadata."""

    id: int
    actor_user_id: int | None = None
    actor_username: str | None = None
    organization_id: int | None = None
    repository_id: int | None = None
    action: str
    target_type: str
    target_id: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    ip_address: str | None = None
    request_id: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PaginatedAuditLogsResponse(BaseModel):
    """Paginated audit trail response."""

    total: int
    limit: int
    offset: int
    items: list[AuditLogItem] = Field(default_factory=list)


class SecurityReadinessCheckItem(BaseModel):
    """Individual production security readiness check."""

    id: str
    label: str
    status: Literal["pass", "warn", "fail"]
    severity: Literal["critical", "high", "medium", "low"]
    detail: str


class SecurityReadinessResponse(BaseModel):
    """Non-secret production security posture report for Super Admins."""

    environment: str
    ready_for_external_users: bool
    audit_log_retention_days: int
    private_repo_data_retention_days: int
    checks: list[SecurityReadinessCheckItem] = Field(default_factory=list)
