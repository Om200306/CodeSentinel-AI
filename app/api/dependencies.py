from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from github.GithubException import GithubException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import set_log_context
from app.database.session import get_db
from app.models import User
from app.services.auth_service import ACCESS_COOKIE_NAME, auth_service
from app.services.github_service import github_services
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

        request.state.auth_jti = payload.get("jti")
        request.state.auth_method = "jwt"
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

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is deactivated.",
        )

    request.state.raw_github_token = token
    request.state.auth_method = "github_pat"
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


require_admin = require_roles("admin")
require_developer = require_roles("admin", "developer")
require_viewer = require_roles("admin", "developer", "viewer")
