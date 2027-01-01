from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin_passkey_session
from app.api.routes.auth import (
    _clear_auth_cookies,
    _set_auth_cookies,
    _to_user_response,
)
from app.config import settings
from app.core.security import ACCESS_COOKIE_NAME, REFRESH_COOKIE_NAME, resolve_client_ip
from app.database.session import get_db
from app.models import User
from app.schemas.admin_auth import (
    AdminLoginOptionsRequest,
    AdminLoginVerifyRequest,
    AdminProfileResponse,
    AdminRecoveryRequest,
    AdminRecoveryResponse,
    StepUpOptionsRequest,
    StepUpVerifyRequest,
    StepUpVerifyResponse,
    WebAuthnOptionsResponse,
)
from app.schemas.auth import LogoutResponse, RefreshTokenRequest, TokenResponse
from app.services.admin_auth_service import admin_auth_service
from app.services.audit_service import audit_service
from app.services.auth_service import auth_service
from app.services.passkey_service import (
    PasskeyCloneDetectedError,
    PasskeyInfrastructureError,
    PasskeyVerificationError,
    passkey_service,
)

router = APIRouter(
    prefix="/admin/auth",
    tags=["Admin Passkey Authentication"],
)


@router.post(
    "/login/options",
    response_model=WebAuthnOptionsResponse,
    status_code=status.HTTP_200_OK,
)
def admin_login_options(
    payload: AdminLoginOptionsRequest,
    db: Annotated[Session, Depends(get_db)],
):
    """Generate WebAuthn assertion options for Admin login (anti-enumeration safe)."""
    user: User | None = None
    anti_enum_empty = False
    if payload.email:
        norm_email = str(payload.email).strip().lower()
        user = db.scalar(
            select(User).where(
                func.lower(User.email) == norm_email,
                User.auth_policy == "passkey_only",
                User.is_active.is_(True),
                User.account_status == "active",
            )
        )
        if user is None:
            anti_enum_empty = True

    try:
        challenge_id, options = passkey_service.generate_authentication_options(
            db,
            purpose="login",
            user=user,
            anti_enumeration_empty=anti_enum_empty,
        )
    except PasskeyInfrastructureError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return WebAuthnOptionsResponse(challenge_id=challenge_id, public_key=options)


@router.post(
    "/login/verify",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
)
def admin_login_verify(
    payload: AdminLoginVerifyRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
):
    """Verify WebAuthn assertion and issue a passkey-bound Admin session."""
    client_ip = resolve_client_ip(request)
    user_agent = request.headers.get("user-agent")
    try:
        user, access_token, refresh_token = admin_auth_service.authenticate_with_passkey(
            db,
            challenge_id=payload.challenge_id,
            credential=payload.credential,
            ip_address=client_ip,
            user_agent=user_agent,
        )
    except PasskeyCloneDetectedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PasskeyVerificationError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except PasskeyInfrastructureError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    _set_auth_cookies(response, access_token, refresh_token)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=max(60, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES) * 60),
        user=_to_user_response(user, auth_method="passkey"),
    )


@router.post(
    "/step-up/options",
    response_model=WebAuthnOptionsResponse,
    status_code=status.HTTP_200_OK,
)
def admin_step_up_options(
    _payload: StepUpOptionsRequest,
    db: Annotated[Session, Depends(get_db)],
    admin_user: Annotated[User, Depends(require_admin_passkey_session)],
):
    """Generate fresh passkey re-authentication challenge for sensitive operations."""
    try:
        challenge_id, options = passkey_service.generate_authentication_options(
            db,
            purpose="step_up",
            user=admin_user,
        )
    except PasskeyInfrastructureError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    return WebAuthnOptionsResponse(challenge_id=challenge_id, public_key=options)


@router.post(
    "/step-up/verify",
    response_model=StepUpVerifyResponse,
    status_code=status.HTTP_200_OK,
)
def admin_step_up_verify(
    payload: StepUpVerifyRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    admin_user: Annotated[User, Depends(require_admin_passkey_session)],
):
    """Verify fresh passkey assertion and record a short-lived step-up proof."""
    try:
        ttl = admin_auth_service.verify_step_up(
            db,
            user=admin_user,
            jti=getattr(request.state, "auth_jti", None),
            challenge_id=payload.challenge_id,
            credential=payload.credential,
            ip_address=resolve_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except PasskeyCloneDetectedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PasskeyVerificationError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except PasskeyInfrastructureError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    return StepUpVerifyResponse(verified=True, expires_in=ttl)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
)
def admin_refresh_token(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    payload: RefreshTokenRequest | None = None,
):
    """Rotate refresh token for a passkey-authenticated Admin session."""
    raw_refresh = (
        (payload.refresh_token if payload and payload.refresh_token else None)
        or request.cookies.get(REFRESH_COOKIE_NAME)
        or ""
    ).strip()
    if not raw_refresh:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token is required.")

    client_ip = resolve_client_ip(request)
    try:
        user, access_token, new_refresh = auth_service.refresh_session_tokens(
            db=db,
            refresh_token=raw_refresh,
            user_agent=request.headers.get("user-agent"),
            ip_address=client_ip,
            require_passkey=True,
        )
    except ValueError as exc:
        _clear_auth_cookies(response)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except PermissionError as exc:
        _clear_auth_cookies(response)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    audit_service.record_audit_event(
        db,
        actor_user_id=user.id,
        organization_id=None,
        repository_id=None,
        action="admin.auth.token_refreshed",
        target_type="user",
        target_id=str(user.id),
        metadata={},
        ip_address=client_ip,
        user_agent=request.headers.get("user-agent"),
        status="success",
    )
    db.commit()
    _set_auth_cookies(response, access_token, new_refresh)
    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_in=max(60, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES) * 60),
        user=_to_user_response(user, auth_method="passkey"),
    )


@router.post(
    "/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
)
def admin_logout(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    payload: RefreshTokenRequest | None = None,
):
    """Revoke current Admin session and clear auth cookies."""
    raw_refresh = (
        (payload.refresh_token if payload and payload.refresh_token else None)
        or request.cookies.get(REFRESH_COOKIE_NAME)
        or ""
    ).strip() or None
    raw_access = (
        request.headers.get("authorization", "")[7:].strip()
        if request.headers.get("authorization", "").lower().startswith("bearer ")
        else (request.cookies.get(ACCESS_COOKIE_NAME) or "").strip()
    )
    access_jti: str | None = None
    actor_user_id: int | None = None
    if raw_access and raw_access.count(".") == 2:
        try:
            decoded = auth_service.decode_access_token(raw_access)
            access_jti = str(decoded.get("jti") or "") or None
            actor_user_id = int(decoded["sub"]) if decoded.get("sub") else None
        except (ValueError, TypeError):
            pass

    auth_service.revoke_session(db=db, refresh_token=raw_refresh, access_jti=access_jti)
    audit_service.record_audit_event(
        db,
        actor_user_id=actor_user_id,
        organization_id=None,
        repository_id=None,
        action="admin.auth.logout",
        target_type="auth_session",
        target_id=access_jti or "refresh",
        metadata={},
        ip_address=resolve_client_ip(request),
        user_agent=request.headers.get("user-agent"),
        status="success",
    )
    db.commit()
    _clear_auth_cookies(response)
    return LogoutResponse(logged_out=True, message="Admin session terminated.")


@router.get(
    "/me",
    response_model=AdminProfileResponse,
    status_code=status.HTTP_200_OK,
)
def admin_me(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    admin_user: Annotated[User, Depends(require_admin_passkey_session)],
):
    """Return profile, passkey count, and org scopes for the authenticated Admin."""
    active_keys = admin_auth_service.active_passkey_count(db, admin_user.id)
    return AdminProfileResponse(
        id=admin_user.id,
        username=admin_user.username,
        email=admin_user.email,
        email_verified=bool(admin_user.email_verified),
        role=admin_user.role,
        platform_role=admin_user.platform_role,  # type: ignore[arg-type]
        account_status=admin_user.account_status,
        auth_policy=admin_user.auth_policy,
        auth_method=str(getattr(request.state, "auth_method", "passkey")),
        is_active=admin_user.is_active,
        active_passkey_count=active_keys,
        requires_backup_passkey=(admin_user.platform_role == "super_admin" and active_keys < 2),
        admin_org_ids=admin_auth_service.get_admin_org_ids(db, admin_user.id),
        last_login_at=admin_user.last_login_at,
        created_at=admin_user.created_at,
    )


@router.post(
    "/recovery/request",
    response_model=AdminRecoveryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def admin_recovery_request(
    payload: AdminRecoveryRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
):
    """Submit an informational recovery request (never grants enrollment authority directly)."""
    client_ip = resolve_client_ip(request)
    norm_email = str(payload.email).strip().lower()
    user = db.scalar(
        select(User).where(
            func.lower(User.email) == norm_email,
            User.auth_policy == "passkey_only",
        )
    )
    if user is not None:
        now = datetime.now(UTC)
        audit_service.record_audit_event(
            db,
            actor_user_id=None,
            organization_id=None,
            repository_id=None,
            action="admin.recovery.requested",
            target_type="user",
            target_id=str(user.id),
            metadata={"reason": (payload.reason or "").strip()[:300]},
            ip_address=client_ip,
            user_agent=request.headers.get("user-agent"),
            status="warning",
        )
        db.commit()
        try:
            from app.tasks.email_tasks import send_admin_recovery_alert_task

            send_admin_recovery_alert_task.delay(
                norm_email,
                now.isoformat(),
                client_ip,
                (payload.reason or "").strip()[:300] or None,
            )
        except Exception as exc:  # noqa: BLE001
            import logging
            logging.getLogger(__name__).warning("Failed to queue recovery alert: %s", exc)

    return AdminRecoveryResponse(
        accepted=True,
        message=(
            "If an administrative account matches that email, the security team has been notified. "
            "Identity verification by an infrastructure operator is required to initiate recovery."
        ),
    )
