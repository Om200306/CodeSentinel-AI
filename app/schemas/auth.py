from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AuthenticatedUserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    github_user_id: int | None = None
    username: str
    email: str | None = None
    email_verified: bool = False
    avatar_url: str | None = None
    role: Literal["admin", "developer", "viewer"]
    platform_role: Literal["super_admin", "user"] = "user"
    account_status: str = "active"
    auth_policy: str = "github_oauth"
    auth_method: str = "github_oauth"
    is_active: bool
    has_github_token: bool = False
    last_login_at: datetime | None = None
    created_at: datetime


class OAuthLoginResponse(BaseModel):
    authorization_url: str
    state: str


class OAuthExchangeRequest(BaseModel):
    code: str = Field(min_length=1, max_length=512)
    state: str = Field(min_length=1, max_length=2048)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: AuthenticatedUserResponse


class RefreshTokenRequest(BaseModel):
    refresh_token: str | None = Field(default=None, min_length=16, max_length=512)


class LogoutResponse(BaseModel):
    logged_out: bool
    message: str


class AdminUserItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    github_user_id: int | None = None
    username: str
    email: str | None = None
    email_verified: bool = False
    avatar_url: str | None = None
    role: str
    platform_role: Literal["super_admin", "user"] = "user"
    account_status: str = "active"
    auth_policy: str = "github_oauth"
    is_active: bool
    last_login_at: datetime | None = None
    created_at: datetime


class PaginatedUsersResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[AdminUserItem]


class UserRoleUpdateRequest(BaseModel):
    role: Literal["admin", "developer", "viewer"]


class PlatformRoleUpdateRequest(BaseModel):
    platform_role: Literal["super_admin", "user"]


class UserStatusUpdateRequest(BaseModel):
    is_active: bool
