from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from github.GithubException import GithubException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import set_log_context
from app.database.session import get_db
from app.models import AuthSession, Organization, OrganizationMember, Repository, User
from app.services.auth_service import ACCESS_COOKIE_NAME, auth_service
from app.services.authorization_service import (
    RepoAccessResolution,
    authorization_service,
)
from app.services.github_app_service import github_app_service
from app.services.github_service import github_services
from app.services.organization_service import organization_service
from app.services.repository_service import repository_service

_bearer_scheme = HTTPBearer(auto_error=False)


def _extract_raw_token(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
) -> str:
    if credentials is not None:
        token = credentials.credentials.strip()
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authentication credentials.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return token

    cookie_token = (request.cookies.get(ACCESS_COOKIE_NAME) or "").strip()
    if cookie_token:
        return cookie_token

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """Authenticate caller via CodeSentinel JWT or explicit GitHub PAT and return active User."""
    token = _extract_raw_token(request, credentials)

    # 3-part dot-delimited tokens are treated strictly as CodeSentinel JWT access tokens.
    if token.count(".") == 2:
        try:
            payload = auth_service.decode_access_token(token)
            user_id = int(payload["sub"])
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc) or "Invalid authentication token.",
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

        try:
            user = db.get(User, user_id)
        except SQLAlchemyError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to resolve authenticated user.",
            ) from exc

        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authenticated user record no longer exists.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not user.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is deactivated.",
            )

        auth_method = str(payload.get("auth_method") or "github_oauth")
        amr = payload.get("amr") if isinstance(payload.get("amr"), list) else [auth_method]
        if auth_method == "passkey":
            sid = payload.get("sid")
            if isinstance(sid, int):
                s_row = db.get(AuthSession, sid)
                if s_row is None or s_row.revoked_at is not None or s_row.user_id != user.id:
                    raise HTTPException(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        detail="Session has been revoked.",
                        headers={"WWW-Authenticate": "Bearer"},
                    )
        request.state.auth_jti = payload.get("jti")
        request.state.auth_method = auth_method
        request.state.auth_amr = amr
        request.state.auth_time = payload.get("auth_time")
        set_log_context(user_id=user.id)
        return user

    # Optional explicit GitHub PAT Bearer authentication for CLI/API callers.
    if not settings.ALLOW_GITHUB_PAT_BEARER:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token format.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        identity = github_services.get_user_by_token(token)
    except GithubException as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="GitHub authentication failed.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    try:
        encrypted_token = auth_service.encrypt_github_token(token)
        user = repository_service.register_user_from_identity(
            db=db,
            github_user_id=identity["github_user_id"],
            username=identity["username"],
            email=identity.get("email"),
            avatar_url=identity.get("avatar_url"),
            encrypted_github_token=encrypted_token,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to resolve authenticated user.",
        ) from exc

    if auth_service.is_passkey_required_for_user(db, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrative accounts cannot authenticate with GitHub PAT tokens.",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated.",
        )

    request.state.raw_github_token = token
    request.state.auth_method = "github_pat"
    request.state.auth_amr = ["github_pat"]
    set_log_context(user_id=user.id)
    return user


def get_user_github_token(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
) -> str | None:
    """Resolve the current user's decrypted GitHub token for scoped GitHub API calls."""
    raw = getattr(request.state, "raw_github_token", None)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return auth_service.decrypt_github_token(getattr(current_user, "encrypted_github_token", None))


def require_roles(*allowed_roles: str) -> Callable[..., User]:
    """Dependency factory enforcing RBAC against User.role."""
    allowed = frozenset(allowed_roles)

    def _role_guard(
        current_user: Annotated[User, Depends(get_current_user)],
    ) -> User:
        if current_user.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions for this operation.",
            )
        return current_user

    return _role_guard


def _has_passkey_uv(request: Request) -> bool:
    amr = getattr(request.state, "auth_amr", None) or []
    return "webauthn" in amr and "uv" in amr


def require_admin_passkey_session(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Require an active Admin account authenticated with a verified WebAuthn passkey."""
    if not auth_service.is_admin_account(db, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrative privileges required for this operation.",
        )
    if getattr(current_user, "account_status", "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrative account is not active.",
        )
    if not _has_passkey_uv(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Passkey authentication with user verification is required.",
        )
    return current_user


def require_super_admin(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Enforce platform-level Super Admin authorization (and passkey UV when policy applies)."""
    if getattr(current_user, "platform_role", "user") != "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super Admin privileges required for this operation.",
        )
    if getattr(current_user, "auth_policy", "github_oauth") == "passkey_only" and not _has_passkey_uv(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Passkey authentication with user verification is required for Super Admin access.",
        )
    return current_user


def require_super_admin_passkey(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Strictly require a Super Admin authenticated via WebAuthn passkey with user verification."""
    if getattr(current_user, "platform_role", "user") != "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Super Admin privileges required for this operation.",
        )
    if getattr(current_user, "account_status", "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrative account is not active.",
        )
    if not _has_passkey_uv(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Passkey authentication with user verification is required.",
        )
    return current_user


require_admin = require_roles("admin")
require_developer = require_roles("admin", "developer")
require_viewer = require_roles("admin", "developer", "viewer")



@dataclass(slots=True)
class OrganizationAuthContext:
    """Verified organization membership context attached by require_org_member."""

    user: User
    organization: Organization
    membership: OrganizationMember


def require_org_member(
    org_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
) -> OrganizationAuthContext:
    """Verify active organization and active user membership within it."""
    try:
        org, membership = organization_service.get_active_org_and_membership(
            db=db,
            org_id=org_id,
            user_id=current_user.id,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    set_log_context(organization_id=org.id)
    return OrganizationAuthContext(
        user=current_user,
        organization=org,
        membership=membership,
    )



@dataclass(slots=True)
class RepoAuthContext:
    """Verified repository authorization context attached by require_repo_permission."""

    user: User
    resolution: RepoAccessResolution


def require_repo_permission(
    permission: str,
    *,
    require_active_repo: bool = False,
) -> Callable[..., RepoAuthContext]:
    """Dependency factory enforcing repository-level RBAC against a path repo_id."""

    def _repo_guard(
        repo_id: int,
        db: Annotated[Session, Depends(get_db)],
        current_user: Annotated[User, Depends(get_current_user)],
    ) -> RepoAuthContext:
        try:
            resolution = authorization_service.check_repo_permission(
                db=db,
                user_id=current_user.id,
                repository_id=repo_id,
                permission=permission,
                require_active_repo=require_active_repo,
            )
        except LookupError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        except PermissionError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            ) from exc

        set_log_context(organization_id=resolution.organization_id)
        return RepoAuthContext(user=current_user, resolution=resolution)

    return _repo_guard



def authorize_repository_target(
    db: Session,
    *,
    current_user: User,
    permission: str,
    repository_id: int | None = None,
    full_name: str | None = None,
    require_active_repo: bool = False,
    require_found: bool = False,
    legacy_missing_as_permission_error: bool = False,
) -> tuple[Repository | None, RepoAccessResolution | None]:
    """Resolve and authorize a target repository for an API endpoint with clean HTTP errors."""
    try:
        repo, resolution = authorization_service.resolve_repo_for_request(
            db,
            user=current_user,
            repository_id=repository_id,
            full_name=full_name,
            permission=permission,
            require_active_repo=require_active_repo,
            legacy_missing_as_permission_error=legacy_missing_as_permission_error,
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    if repo is None:
        if require_found:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Repository not found.",
            )
        return None, None

    if repo.organization_id is not None:
        set_log_context(organization_id=repo.organization_id)
    return repo, resolution


def resolve_repo_github_token(
    db: Session,
    *,
    repo: Repository | None,
    fallback_gh_token: str | None,
    required_capability: str = "contents",
    required_level: str = "read",
) -> str | None:
    """Resolve least-privilege GitHub App installation token for org repos, else caller token."""
    if (
        repo is not None
        and repo.organization_id is not None
        and repo.github_installation_id is not None
    ):
        try:
            return github_app_service.get_repository_installation_token(
                db,
                repository=repo,
                required_capability=required_capability,
                required_level=required_level,
            )
        except LookupError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=str(exc),
            ) from exc
        except PermissionError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(exc),
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=str(exc),
            ) from exc
    return fallback_gh_token
