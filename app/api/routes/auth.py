from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.config import settings
from app.core.security import resolve_client_ip
from app.database.session import get_db
from app.models import User
from app.schemas.auth import (
    AuthenticatedUserResponse,
    LogoutResponse,
    OAuthExchangeRequest,
    OAuthLoginResponse,
    RefreshTokenRequest,
    TokenResponse,
)
from app.services.audit_service import audit_service
from app.services.auth_service import (
    ACCESS_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    auth_service,
)

router = APIRouter(
    prefix="/auth",
    tags=["Authentication"],
)

_optional_bearer = HTTPBearer(auto_error=False)


def _to_user_response(user: User, *, auth_method: str | None = None) -> AuthenticatedUserResponse:
    return AuthenticatedUserResponse(
        id=user.id,
        github_user_id=user.github_user_id,
        username=user.username,
        email=user.email,
        email_verified=bool(getattr(user, "email_verified", False)),
        avatar_url=user.avatar_url,
        role=user.role,  # type: ignore[arg-type]
        platform_role=getattr(user, "platform_role", "user"),  # type: ignore[arg-type]
        account_status=getattr(user, "account_status", "active"),
        auth_policy=getattr(user, "auth_policy", "github_oauth"),
        auth_method=auth_method or getattr(user, "auth_policy", "github_oauth"),
        is_active=user.is_active,
        has_github_token=bool(user.encrypted_github_token),
        last_login_at=user.last_login_at,
        created_at=user.created_at,
    )


def _set_auth_cookies(response: Response, access_token: str, refresh_token: str) -> None:
    secure = bool(settings.AUTH_COOKIE_SECURE or settings.is_production)
    samesite = settings.AUTH_COOKIE_SAMESITE.lower()
    if samesite not in {"lax", "strict", "none"}:
        samesite = "lax"

    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=secure,
        samesite=samesite,  # type: ignore[arg-type]
        max_age=max(60, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES) * 60),
        path="/",
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=secure,
        samesite=samesite,  # type: ignore[arg-type]
        max_age=max(3600, int(settings.REFRESH_TOKEN_EXPIRE_DAYS) * 86400),
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(key=ACCESS_COOKIE_NAME, path="/")
    response.delete_cookie(key=REFRESH_COOKIE_NAME, path="/")


@router.get(
    "/github/login",
    response_model=OAuthLoginResponse,
    status_code=status.HTTP_200_OK,
)
def github_oauth_login(
    redirect_uri: Annotated[str | None, Query()] = None,
    redirect: Annotated[bool, Query()] = False,
):
    """Initiate GitHub OAuth login with cryptographic state and redirect URI validation."""
    try:
        auth_url, state = auth_service.build_github_authorize_url(redirect_uri=redirect_uri)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    if redirect:
        return RedirectResponse(url=auth_url, status_code=status.HTTP_302_FOUND)
    return OAuthLoginResponse(authorization_url=auth_url, state=state)


@router.get("/github/callback")
def github_oauth_callback(
    code: Annotated[str, Query(min_length=1, max_length=512)],
    state: Annotated[str, Query(min_length=1, max_length=2048)],
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    response_mode: Annotated[Literal["redirect", "json"], Query()] = "redirect",
):
    """Handle GitHub OAuth callback, issue HttpOnly session cookies, and redirect safely."""
    client_ip = resolve_client_ip(request)
    try:
        user, access_token, refresh_token, redirect_uri = auth_service.complete_github_oauth(
            db=db,
            code=code,
            state=state,
            user_agent=request.headers.get("user-agent"),
            ip_address=client_ip,
        )
    except (ValueError, PermissionError) as exc:
        audit_service.record_audit_event(
            db,
            actor_user_id=None,
            organization_id=None,
            repository_id=None,
            action="auth.oauth_login_failed",
            target_type="auth",
            target_id="github_oauth",
            metadata={"reason": str(exc)},
            ip_address=client_ip,
        )
        db.commit()
        code_status = (
            status.HTTP_400_BAD_REQUEST
            if isinstance(exc, ValueError)
            else status.HTTP_403_FORBIDDEN
        )
        raise HTTPException(status_code=code_status, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist authenticated session.",
        ) from exc

    audit_service.record_audit_event(
        db,
        actor_user_id=user.id,
        organization_id=None,
        repository_id=None,
        action="auth.oauth_login_succeeded",
        target_type="user",
        target_id=str(user.id),
        metadata={"username": user.username},
        ip_address=client_ip,
    )
    db.commit()

    if response_mode == "json":
        _set_auth_cookies(response, access_token, refresh_token)
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=max(60, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES) * 60),
            user=_to_user_response(user),
        )

    redirect_response = RedirectResponse(url=redirect_uri, status_code=status.HTTP_302_FOUND)
    _set_auth_cookies(redirect_response, access_token, refresh_token)
    return redirect_response


@router.post(
    "/github/exchange",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
)
def github_oauth_exchange(
    payload: OAuthExchangeRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
):
    """Exchange a GitHub OAuth code and validated state for CodeSentinel JWT + refresh tokens."""
    client_ip = resolve_client_ip(request)
    try:
        user, access_token, refresh_token, _redirect_uri = auth_service.complete_github_oauth(
            db=db,
            code=payload.code,
            state=payload.state,
            user_agent=request.headers.get("user-agent"),
            ip_address=client_ip,
        )
    except (ValueError, PermissionError) as exc:
        audit_service.record_audit_event(
            db,
            actor_user_id=None,
            organization_id=None,
            repository_id=None,
            action="auth.oauth_login_failed",
            target_type="auth",
            target_id="github_oauth",
            metadata={"reason": str(exc)},
            ip_address=client_ip,
        )
        db.commit()
        code_status = (
            status.HTTP_400_BAD_REQUEST
            if isinstance(exc, ValueError)
            else status.HTTP_403_FORBIDDEN
        )
        raise HTTPException(status_code=code_status, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist authenticated session.",
        ) from exc

    audit_service.record_audit_event(
        db,
        actor_user_id=user.id,
        organization_id=None,
        repository_id=None,
        action="auth.oauth_login_succeeded",
        target_type="user",
        target_id=str(user.id),
        metadata={"username": user.username},
        ip_address=client_ip,
    )
    db.commit()

    _set_auth_cookies(response, access_token, refresh_token)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=max(60, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES) * 60),
        user=_to_user_response(user),
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
)
def refresh_access_token(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    payload: RefreshTokenRequest | None = None,
):
    """Rotate refresh token and issue a fresh CodeSentinel access token."""
    raw_refresh = (
        (payload.refresh_token if payload and payload.refresh_token else None)
        or request.cookies.get(REFRESH_COOKIE_NAME)
        or ""
    ).strip()
    if not raw_refresh:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token is required.",
        )

    try:
        user, access_token, new_refresh = auth_service.refresh_session_tokens(
            db=db,
            refresh_token=raw_refresh,
            user_agent=request.headers.get("user-agent"),
            ip_address=resolve_client_ip(request),
        )
    except ValueError as exc:
        _clear_auth_cookies(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except PermissionError as exc:
        _clear_auth_cookies(response)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to refresh session.",
        ) from exc

    audit_service.record_audit_event(
        db,
        actor_user_id=user.id,
        organization_id=None,
        repository_id=None,
        action="auth.token_refreshed",
        target_type="user",
        target_id=str(user.id),
        metadata={},
        ip_address=resolve_client_ip(request),
    )
    db.commit()
    _set_auth_cookies(response, access_token, new_refresh)
    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_in=max(60, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES) * 60),
        user=_to_user_response(user),
    )


@router.post(
    "/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
)
def logout(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_optional_bearer)],
    payload: RefreshTokenRequest | None = None,
):
    """Revoke current session/refresh token and clear authentication cookies."""
    raw_refresh = (
        (payload.refresh_token if payload and payload.refresh_token else None)
        or request.cookies.get(REFRESH_COOKIE_NAME)
        or ""
    ).strip() or None

    raw_access = (
        (credentials.credentials.strip() if credentials else "")
        or (request.cookies.get(ACCESS_COOKIE_NAME) or "").strip()
    )
    access_jti: str | None = None
    actor_user_id: int | None = None
    if raw_access and raw_access.count(".") == 2:
        try:
            decoded = auth_service.decode_access_token(raw_access)
            access_jti = str(decoded.get("jti") or "") or None
            actor_user_id = int(decoded["sub"]) if decoded.get("sub") else None
        except (ValueError, TypeError):
            access_jti = None

    try:
        auth_service.revoke_session(
            db=db,
            refresh_token=raw_refresh,
            access_jti=access_jti,
        )
        audit_service.record_audit_event(
            db,
            actor_user_id=actor_user_id,
            organization_id=None,
            repository_id=None,
            action="auth.logout",
            target_type="auth_session",
            target_id=access_jti or "refresh",
            metadata={"had_refresh_token": bool(raw_refresh)},
            ip_address=resolve_client_ip(request),
        )
        db.commit()
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to revoke session.",
        ) from exc

    _clear_auth_cookies(response)
    return LogoutResponse(logged_out=True, message="Logged out successfully.")


@router.get(
    "/me",
    response_model=AuthenticatedUserResponse,
    status_code=status.HTTP_200_OK,
)
def get_me(
    request: Request,
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Return the currently authenticated user's profile and role without exposing tokens."""
    return _to_user_response(current_user, auth_method=getattr(request.state, "auth_method", None))
