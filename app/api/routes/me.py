from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import User
from app.schemas.me import EffectivePermissionsResponse
from app.schemas.organization import (
    PaginatedUserOrganizationsResponse,
    UserOrganizationItem,
)
from app.schemas.repository_rbac import (
    PaginatedAccessibleRepositoriesResponse,
    RepositoryDetailResponse,
)
from app.services.authorization_service import authorization_service
from app.services.organization_service import organization_service
from app.services.repository_service import repository_service

router = APIRouter(
    prefix="/me",
    tags=["Current User"],
)


@router.get(
    "/organizations",
    response_model=PaginatedUserOrganizationsResponse,
    status_code=status.HTTP_200_OK,
)
def get_my_organizations(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Return active organizations accessible to the authenticated user."""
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
            detail="Failed to retrieve accessible organizations.",
        ) from exc


@router.get(
    "/repositories",
    response_model=PaginatedAccessibleRepositoriesResponse,
    status_code=status.HTTP_200_OK,
)
def get_my_repositories(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    organization_id: Annotated[int | None, Query(gt=0)] = None,
    role: Annotated[str | None, Query()] = None,
    repo_status: Annotated[str | None, Query(alias="status")] = "active",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Return repositories accessible to the authenticated user with assigned roles."""
    try:
        rows, total = repository_service.list_user_accessible_repositories(
            db=db,
            user_id=current_user.id,
            organization_id=organization_id,
            role=role,
            status=repo_status,
            limit=limit,
            offset=offset,
        )
        items = [
            RepositoryDetailResponse(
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
                my_role=my_role,
                created_at=repo.created_at,
                updated_at=repo.updated_at,
            )
            for repo, org, my_role in rows
        ]
        return PaginatedAccessibleRepositoriesResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=items,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve accessible repositories.",
        ) from exc


@router.get(
    "/permissions",
    response_model=EffectivePermissionsResponse,
    status_code=status.HTTP_200_OK,
)
def get_my_effective_permissions(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Return effective platform, organization, and per-repository permissions."""
    try:
        snapshot = authorization_service.get_effective_permissions_snapshot(
            db=db,
            user=current_user,
        )
        return EffectivePermissionsResponse(**snapshot)
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to resolve effective permissions.",
        ) from exc
