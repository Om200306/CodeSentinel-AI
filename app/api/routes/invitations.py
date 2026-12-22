from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import User
from app.schemas.invitation import InvitationAcceptResponse, InvitationPreviewResponse
from app.services.invitation_service import invitation_service

router = APIRouter(
    prefix="/invitations",
    tags=["Invitations"],
)


@router.get(
    "/pending",
    response_model=list[InvitationPreviewResponse],
    status_code=status.HTTP_200_OK,
)
def list_my_pending_invitations(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """List pending repository invitations addressed to the current authenticated user."""
    try:
        items = invitation_service.list_pending_for_user(db=db, user=current_user)
        return [InvitationPreviewResponse(**item) for item in items]
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list pending invitations.",
        ) from exc


@router.get(
    "/{token}",
    response_model=InvitationPreviewResponse,
    status_code=status.HTTP_200_OK,
)
def get_invitation_details(
    token: str,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Retrieve invitation details and verify identity compatibility for the authenticated user."""
    try:
        preview = invitation_service.preview_invitation(
            db=db,
            raw_token=token,
            user=current_user,
        )
        return InvitationPreviewResponse(**preview)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve invitation details.",
        ) from exc


@router.post(
    "/{token}/accept",
    response_model=InvitationAcceptResponse,
    status_code=status.HTTP_200_OK,
)
def accept_invitation_by_token(
    token: str,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Verify recipient identity and atomically accept a single-use repository invitation."""
    try:
        result = invitation_service.accept_invitation(
            db=db,
            user=current_user,
            raw_token=token,
        )
        return InvitationAcceptResponse(**result)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to accept invitation.",
        ) from exc


@router.post(
    "/by-id/{invitation_id}/accept",
    response_model=InvitationAcceptResponse,
    status_code=status.HTTP_200_OK,
)
def accept_invitation_by_id(
    invitation_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Accept a pending invitation listed on /invitations/pending after verifying recipient identity."""
    try:
        result = invitation_service.accept_invitation(
            db=db,
            user=current_user,
            invitation_id=invitation_id,
        )
        return InvitationAcceptResponse(**result)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to accept invitation.",
        ) from exc
