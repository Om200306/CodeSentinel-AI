from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.database.session import get_db
from app.models import VALID_USER_ROLES, User
from app.schemas.auth import (
    AdminUserItem,
    PaginatedUsersResponse,
    UserRoleUpdateRequest,
    UserStatusUpdateRequest,
)
from app.services.auth_service import auth_service
from app.services.job_service import job_service

router = APIRouter(
    prefix="/admin",
    tags=["Administration"],
)


def _active_admin_count(db: Session) -> int:
    return int(
        db.scalar(
            select(func.count(User.id)).where(
                User.role == "admin",
                User.is_active.is_(True),
            )
        )
        or 0
    )


@router.get(
    "/users",
    response_model=PaginatedUsersResponse,
    status_code=status.HTTP_200_OK,
)
def list_users(
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List registered users and roles (admin only)."""
    try:
        total = int(db.scalar(select(func.count(User.id))) or 0)
        users = list(
            db.scalars(
                select(User)
                .order_by(User.created_at.desc(), User.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return PaginatedUsersResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[AdminUserItem.model_validate(u) for u in users],
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list users.",
        ) from exc


@router.patch(
    "/users/{user_id}/role",
    response_model=AdminUserItem,
    status_code=status.HTTP_200_OK,
)
def update_user_role(
    user_id: int,
    payload: UserRoleUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
):
    """Update a user's RBAC role (admin only)."""
    if payload.role not in VALID_USER_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported role: {payload.role}",
        )

    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    if target.role == "admin" and payload.role != "admin" and _active_admin_count(db) <= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot demote the last active administrator.",
        )

    try:
        target.role = payload.role
        db.commit()
        db.refresh(target)
        return AdminUserItem.model_validate(target)
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update user role.",
        ) from exc


@router.patch(
    "/users/{user_id}/status",
    response_model=AdminUserItem,
    status_code=status.HTTP_200_OK,
)
def update_user_status(
    user_id: int,
    payload: UserStatusUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    admin_user: Annotated[User, Depends(require_admin)],
):
    """Activate or deactivate a user account (admin only)."""
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    if target.id == admin_user.id and not payload.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Administrators cannot deactivate their own account.",
        )

    if target.role == "admin" and not payload.is_active and _active_admin_count(db) <= 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot deactivate the last active administrator.",
        )

    try:
        target.is_active = payload.is_active
        db.commit()
        db.refresh(target)
        if not payload.is_active:
            auth_service.revoke_all_user_sessions(db=db, user_id=target.id)
        return AdminUserItem.model_validate(target)
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update user status.",
        ) from exc



@router.get(
    "/jobs/health",
    status_code=status.HTTP_200_OK,
)
def get_jobs_health(
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
):
    """Inspect active, pending, stuck background jobs and dead-letter queue (admin only)."""
    try:
        return job_service.get_job_health_summary(db)
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to query background job health.",
        ) from exc


@router.post(
    "/jobs/reap-stuck",
    status_code=status.HTTP_200_OK,
)
def reap_stuck_jobs_endpoint(
    db: Annotated[Session, Depends(get_db)],
    _admin: Annotated[User, Depends(require_admin)],
    max_age_seconds: Annotated[int | None, Query(ge=60, le=86400)] = None,
):
    """Recover stuck background jobs whose worker died or timed out (admin only)."""
    try:
        reaped = job_service.reap_stuck_jobs(db, max_age_seconds=max_age_seconds)
        return {
            "reaped_count": len(reaped),
            "reaped_job_ids": reaped,
        }
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to reap stuck background jobs.",
        ) from exc
