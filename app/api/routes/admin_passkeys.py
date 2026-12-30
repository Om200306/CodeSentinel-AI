from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin_passkey_session
from app.config import settings
from app.core.security import ENROLL_COOKIE_NAME, resolve_client_ip
from app.database.session import get_db
from app.models import PasskeyCredential, User
from app.schemas.admin_auth import (
    AdminVerificationPreviewResponse,
    EnrollmentBindRequest,
    PasskeyEnrollmentCreatedResponse,
    PasskeyEnrollmentRequest,
    PasskeyItem,
    PasskeyListResponse,
    PasskeyRegisterOptionsRequest,
    PasskeyRegisterVerifyRequest,
    PasskeyRegisterVerifyResponse,
    PasskeyRevokeResponse,
    WebAuthnOptionsResponse,
)
from app.services.admin_auth_service import admin_auth_service
from app.services.admin_verification_service import (
    VerificationBindingError,
    VerificationConflictError,
    VerificationError,
    VerificationExpiredError,
    VerificationNotFoundError,
    admin_verification_service,
)
from app.services.passkey_service import (
    PasskeyInfrastructureError,
    PasskeyVerificationError,
)

router = APIRouter(
    prefix="/admin/passkeys",
    tags=["Admin Passkeys"],
)


def _set_enroll_cookie(response: Response, value: str) -> None:
    secure = bool(settings.AUTH_COOKIE_SECURE or settings.is_production)
    samesite = settings.AUTH_COOKIE_SAMESITE.lower()
    if samesite not in {"lax", "strict", "none"}:
        samesite = "lax"
    response.set_cookie(
        key=ENROLL_COOKIE_NAME,
        value=value,
        httponly=True,
        secure=secure,
        samesite=samesite,  # type: ignore[arg-type]
        max_age=1800,
        path="/",
    )


def _clear_enroll_cookie(response: Response) -> None:
    response.delete_cookie(key=ENROLL_COOKIE_NAME, path="/")


@router.post(
    "/enrollment/bind",
    response_model=AdminVerificationPreviewResponse,
    status_code=status.HTTP_200_OK,
)
def bind_enrollment_session(
    payload: EnrollmentBindRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
):
    """Exchange an out-of-band enrollment/handoff secret for a bound HttpOnly cookie."""
    try:
        _req, cookie_val, preview = admin_verification_service.bind_enrollment_secret(
            db,
            enrollment_secret=payload.enrollment_secret,
            request_id=payload.request_id,
            ip_address=resolve_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except VerificationBindingError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
    except VerificationExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    _set_enroll_cookie(response, cookie_val)
    return AdminVerificationPreviewResponse(**preview)


@router.post(
    "/enrollment/request",
    response_model=PasskeyEnrollmentCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def request_new_passkey_enrollment(
    payload: PasskeyEnrollmentRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    admin_user: Annotated[User, Depends(require_admin_passkey_session)],
):
    """Request centralized email approval to add or replace a passkey (requires fresh step-up)."""
    try:
        req, cookie_val = admin_auth_service.request_passkey_enrollment(
            db,
            admin_user=admin_user,
            jti=getattr(request.state, "auth_jti", None),
            credential_name=payload.credential_name,
            request_type=payload.request_type,
            replace_credential_id=payload.replace_credential_id,
            request_ip=resolve_client_ip(request),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except VerificationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    _set_enroll_cookie(response, cookie_val)
    return PasskeyEnrollmentCreatedResponse(
        request_id=req.id,
        request_type=req.request_type,
        status=req.status,
        email_delivery_status=req.email_delivery_status,
        expires_at=req.expires_at,
    )


@router.post(
    "/register/options",
    response_model=WebAuthnOptionsResponse,
    status_code=status.HTTP_200_OK,
)
def passkey_register_options(
    payload: PasskeyRegisterOptionsRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
):
    """Generate WebAuthn registration options for an APPROVED, session-bound request."""
    try:
        challenge_id, options = admin_auth_service.start_passkey_registration(
            db,
            request_id=payload.request_id,
            enroll_cookie=request.cookies.get(ENROLL_COOKIE_NAME),
        )
    except VerificationBindingError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except VerificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VerificationExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PasskeyInfrastructureError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    return WebAuthnOptionsResponse(challenge_id=challenge_id, public_key=options)


@router.post(
    "/register/verify",
    response_model=PasskeyRegisterVerifyResponse,
    status_code=status.HTTP_200_OK,
)
def passkey_register_verify(
    payload: PasskeyRegisterVerifyRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
):
    """Verify attestation response, store passkey, activate account, and consume request atomically."""
    try:
        cred, account_activated = admin_auth_service.complete_passkey_registration(
            db,
            request_id=payload.request_id,
            enroll_cookie=request.cookies.get(ENROLL_COOKIE_NAME),
            challenge_id=payload.challenge_id,
            credential=payload.credential,
            credential_name=payload.credential_name,
            ip_address=resolve_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except VerificationBindingError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except VerificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VerificationExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except PasskeyVerificationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except PasskeyInfrastructureError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc

    _clear_enroll_cookie(response)
    return PasskeyRegisterVerifyResponse(
        credential_id=cred.credential_id,
        credential_name=cred.credential_name,
        account_activated=account_activated,
        status="CONSUMED",
    )


@router.get(
    "",
    response_model=PasskeyListResponse,
    status_code=status.HTTP_200_OK,
)
def list_my_passkeys(
    db: Annotated[Session, Depends(get_db)],
    admin_user: Annotated[User, Depends(require_admin_passkey_session)],
):
    """List registered passkeys belonging strictly to the authenticated Admin."""
    rows = list(
        db.scalars(
            select(PasskeyCredential)
            .where(PasskeyCredential.user_id == admin_user.id)
            .order_by(PasskeyCredential.created_at.desc(), PasskeyCredential.id.desc())
        ).all()
    )
    return PasskeyListResponse(items=[PasskeyItem.model_validate(r) for r in rows])


@router.delete(
    "/{credential_id}",
    response_model=PasskeyRevokeResponse,
    status_code=status.HTTP_200_OK,
)
def revoke_my_passkey(
    credential_id: str,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    admin_user: Annotated[User, Depends(require_admin_passkey_session)],
):
    """Revoke an owned passkey (requires fresh step-up and preserves at least 1 active key)."""
    try:
        cred = admin_auth_service.revoke_passkey(
            db,
            admin_user=admin_user,
            jti=getattr(request.state, "auth_jti", None),
            credential_id=credential_id,
            ip_address=resolve_client_ip(request),
            user_agent=request.headers.get("user-agent"),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return PasskeyRevokeResponse(revoked=True, credential_id=cred.credential_id)
