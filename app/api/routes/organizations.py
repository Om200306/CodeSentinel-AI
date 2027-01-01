from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import (
    OrganizationAuthContext,
    get_current_user,
    require_org_member,
)
from app.database.session import get_db
from app.models import User
from app.schemas.audit import AuditLogItem, PaginatedAuditLogsResponse
from app.schemas.organization import (
    OrganizationDetailResponse,
    OrganizationMemberItem,
    OrganizationRepositoryItem,
    PaginatedOrgMembersResponse,
    PaginatedOrgRepositoriesResponse,
    PaginatedUserOrganizationsResponse,
    UserOrganizationItem,
)
from app.services.audit_service import audit_service
from app.services.organization_service import organization_service

router = APIRouter(
    prefix="/organizations",
    tags=["Organizations"],
)


@router.get(
    "",
    response_model=PaginatedUserOrganizationsResponse,
    status_code=status.HTTP_200_OK,
)
def list_accessible_organizations(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List active organizations where the authenticated user holds an active membership."""
    try:
        rows, total = organization_service.list_user_organizations(
            db=db,
            user_id=current_user.id,
            limit=limit,
            offset=offset,
        )
        items = [
            UserOrganizationItem(
                id=entry["org"].id,
                name=entry["org"].name,
                slug=entry["org"].slug,
                status=entry["org"].status,
                created_by_user_id=entry["org"].created_by_user_id,
                settings=entry["org"].settings,
                created_at=entry["org"].created_at,
                updated_at=entry["org"].updated_at,
                my_org_role=entry["my_org_role"],
                accessible_repository_count=entry["accessible_repository_count"],
            )
            for entry in rows
        ]
        return PaginatedUserOrganizationsResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=items,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list organizations.",
        ) from exc


@router.get(
    "/{org_id}",
    response_model=OrganizationDetailResponse,
    status_code=status.HTTP_200_OK,
)
def get_organization_detail(
    db: Annotated[Session, Depends(get_db)],
    auth_ctx: Annotated[OrganizationAuthContext, Depends(require_org_member)],
):
    """Retrieve details for an accessible active organization."""
    try:
        member_count, repo_count = organization_service.get_organization_summary_counts(
            db=db,
            org_id=auth_ctx.organization.id,
            user_id=auth_ctx.user.id,
        )
        org = auth_ctx.organization
        return OrganizationDetailResponse(
            id=org.id,
            name=org.name,
            slug=org.slug,
            status=org.status,
            created_by_user_id=org.created_by_user_id,
            settings=org.settings,
            created_at=org.created_at,
            updated_at=org.updated_at,
            my_org_role=auth_ctx.membership.role,
            accessible_repository_count=repo_count,
            member_count=member_count,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve organization details.",
        ) from exc


@router.get(
    "/{org_id}/members",
    response_model=PaginatedOrgMembersResponse,
    status_code=status.HTTP_200_OK,
)
def list_organization_members(
    db: Annotated[Session, Depends(get_db)],
    auth_ctx: Annotated[OrganizationAuthContext, Depends(require_org_member)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List active members belonging strictly to the target organization."""
    try:
        items, total = organization_service.list_organization_members(
            db=db,
            org_id=auth_ctx.organization.id,
            limit=limit,
            offset=offset,
        )
        return PaginatedOrgMembersResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[OrganizationMemberItem(**item) for item in items],
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list organization members.",
        ) from exc


@router.get(
    "/{org_id}/repositories",
    response_model=PaginatedOrgRepositoriesResponse,
    status_code=status.HTTP_200_OK,
)
def list_organization_repositories(
    db: Annotated[Session, Depends(get_db)],
    auth_ctx: Annotated[OrganizationAuthContext, Depends(require_org_member)],
    repo_status: Annotated[str | None, Query(alias="status")] = "active",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List repositories in org_id where the caller holds an explicit repository role."""
    try:
        rows, total = organization_service.list_user_organization_repositories(
            db=db,
            org_id=auth_ctx.organization.id,
            user_id=auth_ctx.user.id,
            status=repo_status,
            limit=limit,
            offset=offset,
        )
        items = [
            OrganizationRepositoryItem(
                id=repo.id,
                organization_id=repo.organization_id or auth_ctx.organization.id,
                owner_user_id=repo.owner_user_id,
                github_repo_id=repo.github_repo_id,
                name=repo.name,
                full_name=repo.full_name,
                html_url=repo.html_url,
                is_private=repo.is_private,
                memory_enabled=repo.memory_enabled,
                status=repo.status,
                my_role=role,
                created_at=repo.created_at,
                updated_at=repo.updated_at,
            )
            for repo, role in rows
        ]
        return PaginatedOrgRepositoriesResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=items,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list organization repositories.",
        ) from exc


@router.get(
    "/{org_id}/audit-logs",
    response_model=PaginatedAuditLogsResponse,
    status_code=status.HTTP_200_OK,
)
def list_organization_audit_logs(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    auth_ctx: Annotated[OrganizationAuthContext, Depends(require_org_member)],
    repository_id: Annotated[int | None, Query()] = None,
    action: Annotated[str | None, Query(max_length=100)] = None,
    target_type: Annotated[str | None, Query(max_length=50)] = None,
    since: Annotated[datetime | None, Query()] = None,
    until: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List audit logs scoped to an organization (Super Admin or Organization Admin)."""
    if (
        auth_ctx.user.platform_role != "super_admin"
        and auth_ctx.membership.role != "org_admin"
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Organization Admins or Super Admins can inspect organization audit logs.",
        )
    if getattr(auth_ctx.user, "auth_policy", "github_oauth") == "passkey_only":
        amr = getattr(request.state, "auth_amr", None) or []
        if "webauthn" not in amr or "uv" not in amr:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Passkey authentication with user verification is required.",
            )
    try:
        items, total = audit_service.list_audit_logs(
            db=db,
            organization_id=auth_ctx.organization.id,
            repository_id=repository_id,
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
            detail="Failed to query organization audit logs.",
        ) from exc
