from typing import Literal

from pydantic import BaseModel


class RepoPermissionSummary(BaseModel):
    organization_id: int
    role: str
    status: str
    permissions: list[str]


class EffectivePermissionsResponse(BaseModel):
    user_id: int
    username: str
    platform_role: Literal["super_admin", "user"]
    is_super_admin: bool
    organizations: dict[int, str]
    repositories: dict[int, RepoPermissionSummary]
