import logging
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_user_github_token, require_super_admin
from app.config import settings
from app.database.session import get_db
from app.models import VALID_PLATFORM_ROLES, VALID_USER_ROLES, User
from app.schemas.audit import (
    AuditLogItem,
    PaginatedAuditLogsResponse,
    SecurityReadinessResponse,
)
from app.schemas.auth import (
    AdminUserItem,
    PaginatedUsersResponse,
    PlatformRoleUpdateRequest,
    UserRoleUpdateRequest,
    UserStatusUpdateRequest,
)
from app.schemas.organization import (
    OrganizationCreateRequest,
    OrganizationResponse,
    OrganizationStatusUpdateRequest,
    OrganizationUpdateRequest,
    PaginatedOrganizationsResponse,
)
from app.schemas.repository_rbac import (
    AssignInitialOwnerRequest,
    RepositoryConnectRequest,
    RepositoryDetailResponse,
    RepositoryMemberItem,
)
from app.services.audit_service import audit_service
from app.services.auth_service import auth_service
from app.services.github_service import GitHubTokenMissingError, github_token_scope
from app.services.job_service import job_service
from app.services.organization_service import organization_service
from app.services.repository_service import repository_service

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/admin",
    tags=["Administration"],
)


def _active_super_admin_count(db: Session) -> int:
    return int(
        db.scalar(
            select(func.count(User.id)).where(
                User.platform_role == "super_admin",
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
    _super_admin: Annotated[User, Depends(require_super_admin)],
    platform_role: Annotated[Literal["super_admin", "user"] | None, Query()] = None,
    is_active: Annotated[bool | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List registered platform users and roles (Super Admin only)."""
    try:
        filters = []
        if platform_role is not None:
            filters.append(User.platform_role == platform_role)
        if is_active is not None:
            filters.append(User.is_active.is_(is_active))

        total = int(db.scalar(select(func.count(User.id)).where(*filters)) or 0)
        users = list(
            db.scalars(
                select(User)
                .where(*filters)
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
    "/users/{user_id}/platform-role",
    response_model=AdminUserItem,
    status_code=status.HTTP_200_OK,
)
def update_user_platform_role(
    user_id: int,
    payload: PlatformRoleUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Promote or demote a user's platform role (Super Admin only)."""
    if payload.platform_role not in VALID_PLATFORM_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported platform role: {payload.platform_role}",
        )

    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    if target.platform_role != "super_admin" and payload.platform_role == "super_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Direct promotion to super_admin is disabled. "
                "Use the centralized CLI enrollment workflow with ADMIN_VERIFICATION_EMAIL_ID approval."
            ),
        )

    if (
        target.id == super_admin.id
        and target.platform_role == "super_admin"
        and payload.platform_role != "super_admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Super Admins cannot demote their own platform role.",
        )

    if (
        target.platform_role == "super_admin"
        and payload.platform_role != "super_admin"
        and _active_super_admin_count(db) <= 1
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot demote the last active Super Admin.",
        )

    demoted = target.platform_role == "super_admin" and payload.platform_role != "super_admin"

    previous_platform_role = target.platform_role
    try:
        target.platform_role = payload.platform_role
        if payload.platform_role == "super_admin":
            target.role = "admin"
        elif target.role == "admin":
            target.role = "developer"
        audit_service.record_audit_event(
            db,
            actor_user_id=super_admin.id,
            organization_id=None,
            repository_id=None,
            action="admin.user_platform_role_updated",
            target_type="user",
            target_id=str(target.id),
            metadata={
                "username": target.username,
                "previous_platform_role": previous_platform_role,
                "new_platform_role": target.platform_role,
            },
        )
        db.commit()
        db.refresh(target)
        if demoted:
            auth_service.revoke_all_user_sessions(db=db, user_id=target.id)
        return AdminUserItem.model_validate(target)
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update platform role.",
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
    super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Update a user's legacy RBAC role while preserving Super Admin invariants."""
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

    if target.role != "admin" and payload.role == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Direct promotion to admin/super_admin is disabled. "
                "Use the centralized enrollment workflow with ADMIN_VERIFICATION_EMAIL_ID approval."
            ),
        )

    if (
        target.platform_role == "super_admin"
        and payload.role != "admin"
        and _active_super_admin_count(db) <= 1
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot demote the last active administrator.",
        )

    demoted = target.platform_role == "super_admin" and payload.role != "admin"

    previous_role = target.role
    try:
        target.role = payload.role
        target.platform_role = "super_admin" if payload.role == "admin" else "user"
        audit_service.record_audit_event(
            db,
            actor_user_id=super_admin.id,
            organization_id=None,
            repository_id=None,
            action="admin.user_role_updated",
            target_type="user",
            target_id=str(target.id),
            metadata={
                "username": target.username,
                "previous_role": previous_role,
                "new_role": target.role,
            },
        )
        db.commit()
        db.refresh(target)
        if demoted:
            auth_service.revoke_all_user_sessions(db=db, user_id=target.id)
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
    super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Activate or deactivate a user account (Super Admin only)."""
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    if target.id == super_admin.id and not payload.is_active:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Super Admins cannot deactivate their own account.",
        )

    if (
        target.platform_role == "super_admin"
        and not payload.is_active
        and _active_super_admin_count(db) <= 1
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot deactivate the last active Super Admin.",
        )

    previous_active = target.is_active
    try:
        target.is_active = payload.is_active
        audit_service.record_audit_event(
            db,
            actor_user_id=super_admin.id,
            organization_id=None,
            repository_id=None,
            action="admin.user_status_updated",
            target_type="user",
            target_id=str(target.id),
            metadata={
                "username": target.username,
                "previous_is_active": previous_active,
                "new_is_active": target.is_active,
            },
        )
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
    _super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Inspect active, pending, stuck background jobs and dead-letter queue (Super Admin only)."""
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
    super_admin: Annotated[User, Depends(require_super_admin)],
    max_age_seconds: Annotated[int | None, Query(ge=60, le=86400)] = None,
):
    """Recover stuck background jobs whose worker died or timed out (Super Admin only)."""
    try:
        reaped = job_service.reap_stuck_jobs(db, max_age_seconds=max_age_seconds)
        audit_service.record_audit_event(
            db,
            actor_user_id=super_admin.id,
            organization_id=None,
            repository_id=None,
            action="admin.stuck_jobs_reaped",
            target_type="background_job",
            target_id="batch",
            metadata={"reaped_count": len(reaped)},
        )
        db.commit()
        return {
            "reaped_count": len(reaped),
            "reaped_job_ids": reaped,
        }
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to reap stuck background jobs.",
        ) from exc



@router.post(
    "/organizations",
    response_model=OrganizationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_organization(
    payload: OrganizationCreateRequest,
    db: Annotated[Session, Depends(get_db)],
    super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Create a new organization (Super Admin only)."""
    try:
        org = organization_service.create_organization(
            db=db,
            name=payload.name,
            slug=payload.slug,
            created_by_user=super_admin,
            settings=payload.settings,
        )
        return OrganizationResponse.model_validate(org)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create organization.",
        ) from exc


@router.get(
    "/organizations",
    response_model=PaginatedOrganizationsResponse,
    status_code=status.HTTP_200_OK,
)
def list_organizations_admin(
    db: Annotated[Session, Depends(get_db)],
    _super_admin: Annotated[User, Depends(require_super_admin)],
    org_status: Annotated[str | None, Query(alias="status")] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List all organizations with optional status and search filters (Super Admin only)."""
    try:
        items, total = organization_service.list_all_organizations(
            db=db,
            status=org_status,
            query=q,
            limit=limit,
            offset=offset,
        )
        return PaginatedOrganizationsResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[OrganizationResponse.model_validate(org) for org in items],
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list organizations.",
        ) from exc


@router.patch(
    "/organizations/{org_id}",
    response_model=OrganizationResponse,
    status_code=status.HTTP_200_OK,
)
def update_organization(
    org_id: int,
    payload: OrganizationUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Update organization metadata or settings (Super Admin only)."""
    try:
        org = organization_service.update_organization(
            db=db,
            org_id=org_id,
            actor_user=super_admin,
            name=payload.name,
            settings=payload.settings,
        )
        return OrganizationResponse.model_validate(org)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update organization.",
        ) from exc


@router.patch(
    "/organizations/{org_id}/status",
    response_model=OrganizationResponse,
    status_code=status.HTTP_200_OK,
)
def update_organization_status(
    org_id: int,
    payload: OrganizationStatusUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Activate or suspend an organization (Super Admin only)."""
    try:
        org = organization_service.update_organization_status(
            db=db,
            org_id=org_id,
            new_status=payload.status,
            actor_user=super_admin,
        )
        return OrganizationResponse.model_validate(org)
    except LookupError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update organization status.",
        ) from exc



@router.post(
    "/organizations/{org_id}/repositories",
    response_model=RepositoryDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def admin_connect_repository(
    org_id: int,
    payload: RepositoryConnectRequest,
    db: Annotated[Session, Depends(get_db)],
    super_admin: Annotated[User, Depends(require_super_admin)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Connect a GitHub repository to an organization and assign its initial owner (Super Admin)."""
    if payload.initial_owner_user_id is None and not (
        payload.initial_owner_github_username and payload.initial_owner_github_username.strip()
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Super Admin must specify initial_owner_user_id or initial_owner_github_username.",
        )
    try:
        with github_token_scope(gh_token):
            repo, org = repository_service.connect_repository_to_organization(
                db=db,
                org_id=org_id,
                owner=payload.owner,
                repo_name=payload.repo_name,
                actor_user=super_admin,
                initial_owner_user_id=payload.initial_owner_user_id,
                initial_owner_github_username=payload.initial_owner_github_username,
                github_installation_id=payload.github_installation_id,
            )
        return RepositoryDetailResponse(
            id=repo.id,
            organization_id=repo.organization_id or org.id,
            organization_name=org.name,
            owner_user_id=repo.owner_user_id or 0,
            github_installation_id=repo.github_installation_id,
            github_repo_id=repo.github_repo_id,
            name=repo.name,
            full_name=repo.full_name,
            html_url=repo.html_url,
            is_private=repo.is_private,
            memory_enabled=repo.memory_enabled,
            status=repo.status,
            settings=dict(repo.settings or {}),
            my_role="owner" if repo.owner_user_id == super_admin.id else "none",
            created_at=repo.created_at,
            updated_at=repo.updated_at,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except GitHubTokenMissingError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to connect repository.",
        ) from exc


@router.post(
    "/organizations/{org_id}/repositories/{repo_id}/assign-owner",
    response_model=RepositoryMemberItem,
    status_code=status.HTTP_200_OK,
)
def assign_initial_repository_owner(
    org_id: int,
    repo_id: int,
    payload: AssignInitialOwnerRequest,
    db: Annotated[Session, Depends(get_db)],
    super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Assign or reassign a repository owner within an active organization (Super Admin)."""
    try:
        member, target_user = repository_service.assign_initial_repository_owner(
            db=db,
            org_id=org_id,
            repository_id=repo_id,
            actor_user=super_admin,
            target_user_id=payload.user_id,
            target_github_username=payload.github_username,
            previous_owner_new_role=payload.previous_owner_new_role,
        )
        return RepositoryMemberItem(
            id=member.id,
            organization_id=member.organization_id,
            repository_id=member.repository_id,
            user_id=target_user.id,
            username=target_user.username,
            email=target_user.email,
            avatar_url=target_user.avatar_url,
            role=member.role,
            assigned_by_user_id=member.assigned_by_user_id,
            created_at=member.created_at,
            updated_at=member.updated_at,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        logger.exception(
            "Failed to assign repository owner for org_id=%s repo_id=%s",
            org_id,
            repo_id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to assign repository owner.",
        ) from exc


@router.get(
    "/audit-logs",
    response_model=PaginatedAuditLogsResponse,
    status_code=status.HTTP_200_OK,
)
def list_admin_audit_logs(
    db: Annotated[Session, Depends(get_db)],
    _super_admin: Annotated[User, Depends(require_super_admin)],
    organization_id: Annotated[int | None, Query()] = None,
    repository_id: Annotated[int | None, Query()] = None,
    actor_user_id: Annotated[int | None, Query()] = None,
    action: Annotated[str | None, Query(max_length=100)] = None,
    target_type: Annotated[str | None, Query(max_length=50)] = None,
    since: Annotated[datetime | None, Query()] = None,
    until: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Query platform-wide immutable audit logs (Super Admin only)."""
    try:
        items, total = audit_service.list_audit_logs(
            db=db,
            organization_id=organization_id,
            repository_id=repository_id,
            actor_user_id=actor_user_id,
            action=action,
            target_type=target_type,
            since=since,
            until=until,
            limit=limit,
            offset=offset,
        )
        return PaginatedAuditLogsResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[AuditLogItem(**item) for item in items],
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to query audit logs.",
        ) from exc


@router.get(
    "/security/readiness",
    response_model=SecurityReadinessResponse,
    status_code=status.HTTP_200_OK,
)
def get_security_readiness(
    _super_admin: Annotated[User, Depends(require_super_admin)],
):
    """Inspect non-secret production security checklist before onboarding external users."""
    report = settings.evaluate_production_security()
    return SecurityReadinessResponse(**report)
