from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class GitHubInstallationLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    installation_id: int = Field(gt=0)
    state: str | None = Field(default=None, max_length=2048)


class GitHubInstallationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    organization_id: int
    installation_id: int
    account_login: str
    account_type: str
    status: str
    permissions: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class GitHubInstallationSetupUrlResponse(BaseModel):
    setup_url: str
    state: str


class GitHubInstallationRepoItem(BaseModel):
    github_repo_id: int
    name: str
    full_name: str
    html_url: str
    private: bool
    default_branch: str | None = None
    already_connected: bool = False


class GitHubWebhookAckResponse(BaseModel):
    received: bool
    event: str
    delivery_id: str | None = None
    status: str
    details: dict[str, Any] = Field(default_factory=dict)
