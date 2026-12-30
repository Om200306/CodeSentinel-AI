from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user, require_super_admin_passkey
from app.config import settings
from app.core.security import ENROLL_COOKIE_NAME, resolve_client_ip
from app.database.session import get_db
from app.models import User
from app.schemas.admin_auth import (
    AdminVerificationPreviewResponse,
    CreateOrgAdminRequest,
    CreateOrgAdminResponse,
    VerificationDecisionRequest,
    VerificationTokenRequest,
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

router = APIRouter(
    prefix="/admin",
    tags=["Admin Verification"],
)


def _optional_current_user(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> User | None:
    try:
        auth_header = (request.headers.get("authorization") or "").strip()
        creds = None
        if auth_header.lower().startswith("bearer "):
            creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=auth_header[7:].strip())
        return get_current_user(request=request, credentials=creds, db=db)
    except HTTPException:
        return None


@router.post(
    "/users",
    response_model=CreateOrgAdminResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_organization_admin(
    payload: CreateOrgAdminRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    super_admin: Annotated[User, Depends(require_super_admin_passkey)],
):
    """Create a pending Organization Admin account and send approval ONLY to ADMIN_VERIFICATION_EMAIL_ID."""
    try:
        target_user, req, handoff_code = admin_auth_service.create_org_admin_request(
            db,
            actor_super_admin=super_admin,
            organization_id=payload.organization_id,
            email=str(payload.email),
            username=payload.username,
            request_ip=resolve_client_ip(request),
        )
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

    return CreateOrgAdminResponse(
        request_id=req.id,
        user_id=target_user.id,
        email=target_user.email or "",
        organization_id=payload.organization_id,
        requested_role=req.requested_role,
        status=req.status,
        email_delivery_status=req.email_delivery_status,
        expires_at=req.expires_at,
        enrollment_handoff_code=handoff_code,
    )


@router.post(
    "/verification/preview",
    response_model=AdminVerificationPreviewResponse,
    status_code=status.HTTP_200_OK,
)
def preview_verification_request(
    payload: VerificationTokenRequest,
    db: Annotated[Session, Depends(get_db)],
):
    """Strictly read-only preview of a verification request (safe against email scanners)."""
    try:
        data = admin_verification_service.preview_by_token(db, raw_token=payload.token)
    except VerificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return AdminVerificationPreviewResponse(**data)


@router.post(
    "/verification/approve",
    response_model=AdminVerificationPreviewResponse,
    status_code=status.HTTP_200_OK,
)
def approve_verification_request(
    payload: VerificationDecisionRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[User | None, Depends(_optional_current_user)],
):
    """Explicitly approve a pending Admin verification request."""
    approver_user_id: int | None = None
    if settings.ADMIN_APPROVER_REQUIRE_PASSKEY:
        amr = getattr(request.state, "auth_amr", None) or []
        if caller is None or caller.platform_role != "super_admin" or "webauthn" not in amr or "uv" not in amr:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Approver must be authenticated with a trusted Super Admin passkey.",
            )
        approver_user_id = caller.id
    elif caller is not None:
        approver_user_id = caller.id

    try:
        req = admin_verification_service.approve_by_token(
            db,
            raw_token=payload.token,
            confirm=payload.confirm,
            approver_ip=resolve_client_ip(request),
            approver_user_id=approver_user_id,
            decision_note=payload.decision_note,
            user_agent=request.headers.get("user-agent"),
        )
    except VerificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VerificationExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except VerificationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return AdminVerificationPreviewResponse(**admin_verification_service._serialize_preview(db, req))


@router.post(
    "/verification/reject",
    response_model=AdminVerificationPreviewResponse,
    status_code=status.HTTP_200_OK,
)
def reject_verification_request(
    payload: VerificationDecisionRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[User | None, Depends(_optional_current_user)],
):
    """Explicitly reject a pending Admin verification request."""
    try:
        req = admin_verification_service.reject_by_token(
            db,
            raw_token=payload.token,
            confirm=payload.confirm,
            approver_ip=resolve_client_ip(request),
            approver_user_id=caller.id if caller else None,
            decision_note=payload.decision_note,
            user_agent=request.headers.get("user-agent"),
        )
    except VerificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VerificationExpiredError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except VerificationConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except VerificationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return AdminVerificationPreviewResponse(**admin_verification_service._serialize_preview(db, req))


@router.get(
    "/verification/status",
    response_model=AdminVerificationPreviewResponse,
    status_code=status.HTTP_200_OK,
)
def get_verification_status(
    request: Request,
    request_id: Annotated[str, Query(min_length=8, max_length=64)],
    db: Annotated[Session, Depends(get_db)],
    caller: Annotated[User | None, Depends(_optional_current_user)],
):
    """Poll approval status for a bound enrollment session or owning authenticated user."""
    try:
        data = admin_verification_service.get_status(
            db,
            request_id=request_id,
            caller_user=caller,
            cookie_val=request.cookies.get(ENROLL_COOKIE_NAME),
        )
    except VerificationNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except VerificationBindingError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return AdminVerificationPreviewResponse(**data)
