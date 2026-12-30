from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import (
    authorize_repository_target,
    get_current_user,
    get_user_github_token,
)
from app.database.session import get_db
from app.models import Organization, OrganizationMember, Repository, User
from app.schemas.audit import AuditLogItem, PaginatedAuditLogsResponse
from app.schemas.invitation import (
    CreateInvitationRequest,
    InvitationResponse,
    PaginatedInvitationsResponse,
)
from app.schemas.repository_rbac import (
    OwnershipTransferResponse,
    PaginatedAccessibleRepositoriesResponse,
    PaginatedRepoMembersResponse,
    RemoveRepoMemberResponse,
    RepositoryArchiveRequest,
    RepositoryConnectRequest,
    RepositoryDetailResponse,
    RepositoryMemberItem,
    RepositoryMemberRoleUpdateRequest,
    RepositorySettingsUpdateRequest,
    TransferOwnershipRequest,
)
from app.services.audit_service import audit_service
from app.services.authorization_service import PERM_REPO_SETTINGS
from app.services.github_service import GitHubTokenMissingError, github_token_scope
from app.services.invitation_service import invitation_service
from app.services.repository_service import repository_service

router = APIRouter(
    tags=["Repositories & Memberships"],
)


def _to_repo_detail(
    repo: Repository,
    org: Organization,
    my_role: str,
) -> RepositoryDetailResponse:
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
        my_role=my_role,
        created_at=repo.created_at,
        updated_at=repo.updated_at,
    )


def _require_can_connect_repo(
    db: Session,
    *,
    org_id: int,
    current_user: User,
    request: Request | None = None,
) -> None:
    if current_user.platform_role == "super_admin":
        return
    member = db.scalar(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.user_id == current_user.id,
            OrganizationMember.status == "active",
            OrganizationMember.role == "org_admin",
        )
    )
    if member is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Super Admins or Organization Admins can connect repositories.",
        )
    if request is not None and getattr(current_user, "auth_policy", "github_oauth") == "passkey_only":
        amr = getattr(request.state, "auth_amr", None) or []
        if "webauthn" not in amr or "uv" not in amr:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Passkey authentication with user verification is required.",
            )


@router.post(
    "/organizations/{org_id}/repositories",
    response_model=RepositoryDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def connect_repository(
    org_id: int,
    request: Request,
    payload: RepositoryConnectRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    gh_token: Annotated[str | None, Depends(get_user_github_token)],
):
    """Connect a GitHub repository to an active organization (Super Admin or Org Admin)."""
    _require_can_connect_repo(db, org_id=org_id, current_user=current_user, request=request)
    try:
        with github_token_scope(gh_token):
            repo, org = repository_service.connect_repository_to_organization(
                db=db,
                org_id=org_id,
                owner=payload.owner,
                repo_name=payload.repo_name,
                actor_user=current_user,
                initial_owner_user_id=payload.initial_owner_user_id,
                initial_owner_github_username=payload.initial_owner_github_username,
                github_installation_id=payload.github_installation_id,
            )
        my_role = "owner" if repo.owner_user_id == current_user.id else "none"
        return _to_repo_detail(repo, org, my_role)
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


@router.get(
    "/repositories",
    response_model=PaginatedAccessibleRepositoriesResponse,
    status_code=status.HTTP_200_OK,
)
def list_accessible_repositories(
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    organization_id: Annotated[int | None, Query(gt=0)] = None,
    role: Annotated[str | None, Query()] = None,
    repo_status: Annotated[str | None, Query(alias="status")] = "active",
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List repositories accessible to the authenticated user via explicit memberships."""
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
        return PaginatedAccessibleRepositoriesResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[_to_repo_detail(repo, org, my_role) for repo, org, my_role in rows],
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list accessible repositories.",
        ) from exc


@router.get(
    "/repositories/{repo_id}",
    response_model=RepositoryDetailResponse,
    status_code=status.HTTP_200_OK,
)
def get_repository_details(
    repo_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Retrieve details for an authorized repository."""
    try:
        repo, org, membership = repository_service.get_accessible_repository(
            db=db,
            repository_id=repo_id,
            user_id=current_user.id,
        )
        return _to_repo_detail(repo, org, membership.role)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve repository details.",
        ) from exc


@router.patch(
    "/repositories/{repo_id}/settings",
    response_model=RepositoryDetailResponse,
    status_code=status.HTTP_200_OK,
)
def update_repository_settings(
    repo_id: int,
    payload: RepositorySettingsUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Update repository-level configuration (Repository Owner only)."""
    try:
        repo, org, membership = repository_service.update_repository_settings(
            db=db,
            repository_id=repo_id,
            actor_user=current_user,
            memory_enabled=payload.memory_enabled,
            allow_developer_pr_publish=payload.allow_developer_pr_publish,
            auto_review_prs=payload.auto_review_prs,
        )
        return _to_repo_detail(repo, org, membership.role)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update repository settings.",
        ) from exc


@router.post(
    "/repositories/{repo_id}/archive",
    response_model=RepositoryDetailResponse,
    status_code=status.HTTP_200_OK,
)
def archive_repository(
    repo_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    payload: RepositoryArchiveRequest | None = None,
):
    """Archive a repository (Repository Owner only)."""
    try:
        repo, org, membership = repository_service.update_repository_lifecycle(
            db=db,
            repository_id=repo_id,
            actor_user=current_user,
            target_status="archived",
            reason=payload.reason if payload else None,
        )
        return _to_repo_detail(repo, org, membership.role)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to archive repository.",
        ) from exc


@router.delete(
    "/repositories/{repo_id}",
    response_model=RepositoryDetailResponse,
    status_code=status.HTTP_200_OK,
)
def disconnect_repository(
    repo_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Soft-disconnect a repository from the organization (Repository Owner only)."""
    try:
        repo, org, membership = repository_service.update_repository_lifecycle(
            db=db,
            repository_id=repo_id,
            actor_user=current_user,
            target_status="disconnected",
        )
        return _to_repo_detail(repo, org, membership.role)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to disconnect repository.",
        ) from exc


@router.post(
    "/repositories/{repo_id}/transfer-ownership",
    response_model=OwnershipTransferResponse,
    status_code=status.HTTP_200_OK,
)
def transfer_repository_ownership(
    repo_id: int,
    payload: TransferOwnershipRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Atomically transfer repository ownership to another active member of the same organization."""
    try:
        result = repository_service.transfer_repository_ownership(
            db=db,
            repository_id=repo_id,
            current_owner_user=current_user,
            new_owner_user_id=payload.new_owner_user_id,
            previous_owner_new_role=payload.previous_owner_new_role,
        )
        return OwnershipTransferResponse(**result)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to transfer repository ownership.",
        ) from exc


@router.get(
    "/repositories/{repo_id}/members",
    response_model=PaginatedRepoMembersResponse,
    status_code=status.HTTP_200_OK,
)
def list_repository_members(
    repo_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List repository members (Owner and Developer only)."""
    try:
        items, total = repository_service.list_repository_members(
            db=db,
            repository_id=repo_id,
            actor_user_id=current_user.id,
            limit=limit,
            offset=offset,
        )
        return PaginatedRepoMembersResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[RepositoryMemberItem(**item) for item in items],
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list repository members.",
        ) from exc


@router.patch(
    "/repositories/{repo_id}/members/{user_id}",
    response_model=RepositoryMemberItem,
    status_code=status.HTTP_200_OK,
)
def update_repository_member_role(
    repo_id: int,
    user_id: int,
    payload: RepositoryMemberRoleUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Update a developer or viewer role on a repository (Repository Owner only)."""
    try:
        item = repository_service.update_repository_member_role(
            db=db,
            repository_id=repo_id,
            target_user_id=user_id,
            new_role=payload.role,
            actor_user=current_user,
        )
        return RepositoryMemberItem(**item)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update repository member role.",
        ) from exc


@router.delete(
    "/repositories/{repo_id}/members/{user_id}",
    response_model=RemoveRepoMemberResponse,
    status_code=status.HTTP_200_OK,
)
def remove_repository_member(
    repo_id: int,
    user_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Remove a developer or viewer from a repository (Repository Owner only)."""
    try:
        repository_service.remove_repository_member(
            db=db,
            repository_id=repo_id,
            target_user_id=user_id,
            actor_user=current_user,
        )
        return RemoveRepoMemberResponse(
            removed=True,
            repository_id=repo_id,
            user_id=user_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to remove repository member.",
        ) from exc



@router.post(
    "/repositories/{repo_id}/members/invitations",
    response_model=InvitationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_repository_invitation(
    repo_id: int,
    payload: CreateInvitationRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Invite a developer or viewer to a repository (Repository Owner only)."""
    try:
        inv, invite_url, email_dispatched = invitation_service.create_invitation(
            db=db,
            repository_id=repo_id,
            actor_user=current_user,
            role=payload.role,
            github_username=payload.github_username,
            email=payload.email,
        )
        return InvitationResponse.model_validate(inv).model_copy(
            update={
                "invitation_url": invite_url,
                "email_dispatched": email_dispatched,
            }
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create invitation.",
        ) from exc


@router.get(
    "/repositories/{repo_id}/invitations",
    response_model=PaginatedInvitationsResponse,
    status_code=status.HTTP_200_OK,
)
def list_repository_invitations(
    repo_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    invite_status: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List repository invitations (Repository Owner only)."""
    try:
        items, total = invitation_service.list_repository_invitations(
            db=db,
            repository_id=repo_id,
            actor_user=current_user,
            status=invite_status,
            limit=limit,
            offset=offset,
        )
        return PaginatedInvitationsResponse(
            total=total,
            limit=limit,
            offset=offset,
            items=[InvitationResponse.model_validate(item) for item in items],
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list invitations.",
        ) from exc


@router.post(
    "/repositories/{repo_id}/invitations/{invitation_id}/cancel",
    response_model=InvitationResponse,
    status_code=status.HTTP_200_OK,
)
def cancel_repository_invitation(
    repo_id: int,
    invitation_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Cancel a pending invitation (Repository Owner only)."""
    try:
        inv = invitation_service.cancel_invitation(
            db=db,
            repository_id=repo_id,
            invitation_id=invitation_id,
            actor_user=current_user,
        )
        return InvitationResponse.model_validate(inv)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to cancel invitation.",
        ) from exc


@router.post(
    "/repositories/{repo_id}/invitations/{invitation_id}/resend",
    response_model=InvitationResponse,
    status_code=status.HTTP_200_OK,
)
def resend_repository_invitation(
    repo_id: int,
    invitation_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Rotate token and extend expiration for a pending/expired invitation (Repository Owner only)."""
    try:
        inv, invite_url, email_dispatched = invitation_service.resend_invitation(
            db=db,
            repository_id=repo_id,
            invitation_id=invitation_id,
            actor_user=current_user,
        )
        return InvitationResponse.model_validate(inv).model_copy(
            update={
                "invitation_url": invite_url,
                "email_dispatched": email_dispatched,
            }
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to resend invitation.",
        ) from exc


@router.get(
    "/repositories/{repo_id}/audit-logs",
    response_model=PaginatedAuditLogsResponse,
    status_code=status.HTTP_200_OK,
)
def list_repository_audit_logs(
    repo_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    action: Annotated[str | None, Query(max_length=100)] = None,
    target_type: Annotated[str | None, Query(max_length=50)] = None,
    since: Annotated[datetime | None, Query()] = None,
    until: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """List audit logs scoped to a specific repository (Repository Owner or Super Admin)."""
    repo: Repository | None
    if current_user.platform_role == "super_admin":
        repo = db.get(Repository, repo_id)
        if repo is None or repo.status == "disconnected":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Repository not found.",
            )
    else:
        repo, _ = authorize_repository_target(
            db,
            current_user=current_user,
            repository_id=repo_id,
            permission=PERM_REPO_SETTINGS,
            require_active_repo=False,
            require_found=True,
            legacy_missing_as_permission_error=False,
        )
        if repo is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Repository not found.",
            )

    try:
        items, total = audit_service.list_audit_logs(
            db=db,
            repository_id=repo.id,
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
            detail="Failed to query repository audit logs.",
        ) from exc
