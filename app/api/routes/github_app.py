from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import GitHubInstallation, Organization, OrganizationMember, User
from app.schemas.github_app import (
    GitHubInstallationLinkRequest,
    GitHubInstallationRepoItem,
    GitHubInstallationResponse,
    GitHubInstallationSetupUrlResponse,
)
from app.services.github_app_service import github_app_service

router = APIRouter(
    prefix="/organizations/{org_id}/github",
    tags=["GitHub App"],
)


def _require_org_installation_admin(
    db: Session,
    *,
    org_id: int,
    current_user: User,
    request: Request | None = None,
) -> Organization:
    org = db.get(Organization, org_id)
    if org is None or org.status == "deleted":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found.")

    if current_user.platform_role == "super_admin":
        if org.status != "active":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization is suspended.")
        return org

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
            detail="Only Super Admins or Organization Admins can manage GitHub App installations.",
        )
    if org.status != "active":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Organization is suspended.")
    if request is not None and getattr(current_user, "auth_policy", "github_oauth") == "passkey_only":
        amr = getattr(request.state, "auth_amr", None) or []
        if "webauthn" not in amr or "uv" not in amr:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Passkey authentication with user verification is required.",
            )
    return org


@router.get(
    "/installations/setup-url",
    response_model=GitHubInstallationSetupUrlResponse,
    status_code=status.HTTP_200_OK,
)
def get_installation_setup_url(
    org_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Generate a signed GitHub App installation URL bound to org_id."""
    _require_org_installation_admin(db, org_id=org_id, current_user=current_user, request=request)
    try:
        setup_url, state = github_app_service.build_installation_setup_url(
            organization_id=org_id,
            actor_user_id=current_user.id,
        )
        return GitHubInstallationSetupUrlResponse(setup_url=setup_url, state=state)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc


@router.post(
    "/installations",
    response_model=GitHubInstallationResponse,
    status_code=status.HTTP_201_CREATED,
)
def link_github_installation(
    org_id: int,
    request: Request,
    payload: GitHubInstallationLinkRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """Link a GitHub App installation ID to an organization."""
    _require_org_installation_admin(db, org_id=org_id, current_user=current_user, request=request)
    try:
        inst = github_app_service.link_installation_to_organization(
            db,
            organization_id=org_id,
            installation_id=payload.installation_id,
            actor_user=current_user,
            state=payload.state,
        )
        return GitHubInstallationResponse.model_validate(inst)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to link GitHub App installation.",
        ) from exc


@router.get(
    "/installations",
    response_model=list[GitHubInstallationResponse],
    status_code=status.HTTP_200_OK,
)
def list_org_installations(
    org_id: int,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """List GitHub App installations linked to an organization."""
    _require_org_installation_admin(db, org_id=org_id, current_user=current_user, request=request)
    rows = list(
        db.scalars(
            select(GitHubInstallation)
            .where(
                GitHubInstallation.organization_id == org_id,
                GitHubInstallation.status != "deleted",
            )
            .order_by(GitHubInstallation.created_at.desc())
        ).all()
    )
    return [GitHubInstallationResponse.model_validate(item) for item in rows]


@router.get(
    "/installations/{installation_pk}/repositories",
    response_model=list[GitHubInstallationRepoItem],
    status_code=status.HTTP_200_OK,
)
def list_installation_available_repositories(
    org_id: int,
    request: Request,
    installation_pk: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    """List GitHub repositories authorized under an organization's GitHub App installation."""
    _require_org_installation_admin(db, org_id=org_id, current_user=current_user, request=request)
    try:
        items = github_app_service.list_installation_repositories(
            db,
            organization_id=org_id,
            installation_pk=installation_pk,
        )
        return [GitHubInstallationRepoItem(**item) for item in items]
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
