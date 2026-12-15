from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user, require_developer
from app.database.session import get_db
from app.models import User
from app.schemas.review_memory import (
    ClearMemoryResponse,
    RepositoryMemorySettingsRequest,
    RepositoryMemorySettingsResponse,
    ReviewMemoryItem,
    ReviewMemoryListResponse,
    ReviewMemoryStatusUpdateRequest,
)
from app.services.repository_service import repository_service
from app.services.review_memory_service import review_memory_service

router = APIRouter(
    prefix="/memory",
    tags=["Review Memory"],
)


def _get_owned_repo(
    db: Session,
    repository_id: int,
    user_id: int,
):
    repo = repository_service.get_repository_by_id(
        db=db,
        repository_id=repository_id,
        user_id=user_id,
    )
    if repo is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Repository {repository_id} not found.",
        )
    return repo


@router.get(
    "/{repository_id}",
    response_model=ReviewMemoryListResponse,
    status_code=status.HTTP_200_OK,
)
def list_repository_memories(
    repository_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
    memory_status: Annotated[str | None, Query(alias="status")] = None,
    category: Annotated[str | None, Query()] = None,
    file_path: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """View stored review memory records for an owned repository."""
    try:
        repo = _get_owned_repo(db, repository_id, current_user.id)
        items, total = review_memory_service.list_memories(
            db=db,
            repository_id=repo.id,
            status=memory_status,
            category=category,
            file_path=file_path,
            limit=limit,
            offset=offset,
        )
        return ReviewMemoryListResponse(
            repository_id=repo.id,
            full_name=repo.full_name,
            memory_enabled=repo.memory_enabled,
            total=total,
            limit=limit,
            offset=offset,
            items=[ReviewMemoryItem.model_validate(item) for item in items],
        )
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve review memory.",
        ) from exc


@router.patch(
    "/{repository_id}/settings",
    response_model=RepositoryMemorySettingsResponse,
    status_code=status.HTTP_200_OK,
)
def update_repository_memory_settings(
    repository_id: int,
    payload: RepositoryMemorySettingsRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_developer)],
):
    """Enable or disable review memory for a repository."""
    try:
        repo = _get_owned_repo(db, repository_id, current_user.id)
        updated = review_memory_service.set_repository_memory_enabled(
            db=db,
            repository_id=repo.id,
            enabled=payload.memory_enabled,
        )
        assert updated is not None
        return RepositoryMemorySettingsResponse(
            repository_id=updated.id,
            full_name=updated.full_name,
            memory_enabled=updated.memory_enabled,
        )
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update review memory settings.",
        ) from exc


@router.patch(
    "/{repository_id}/items/{memory_id}",
    response_model=ReviewMemoryItem,
    status_code=status.HTTP_200_OK,
)
def update_memory_item_status(
    repository_id: int,
    memory_id: int,
    payload: ReviewMemoryStatusUpdateRequest,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_developer)],
):
    """Mark a memory record as dismissed, accepted, addressed, or open."""
    try:
        repo = _get_owned_repo(db, repository_id, current_user.id)
        updated = review_memory_service.update_memory_status(
            db=db,
            repository_id=repo.id,
            memory_id=memory_id,
            new_status=payload.status,
            resolution_note=payload.resolution_note,
        )
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Review memory {memory_id} not found.",
            )
        return ReviewMemoryItem.model_validate(updated)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update review memory record.",
        ) from exc


@router.delete(
    "/{repository_id}/items/{memory_id}",
    status_code=status.HTTP_200_OK,
)
def delete_memory_item(
    repository_id: int,
    memory_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_developer)],
):
    """Delete an individual review memory record."""
    try:
        repo = _get_owned_repo(db, repository_id, current_user.id)
        deleted = review_memory_service.delete_memory(
            db=db,
            repository_id=repo.id,
            memory_id=memory_id,
        )
        if not deleted:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Review memory {memory_id} not found.",
            )
        return {"deleted": True, "memory_id": memory_id}
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to delete review memory record.",
        ) from exc


@router.delete(
    "/{repository_id}",
    response_model=ClearMemoryResponse,
    status_code=status.HTTP_200_OK,
)
def clear_repository_memory(
    repository_id: int,
    db: Annotated[Session, Depends(get_db)],
    current_user: Annotated[User, Depends(require_developer)],
):
    """Clear all stored review memory records for an owned repository."""
    try:
        repo = _get_owned_repo(db, repository_id, current_user.id)
        count = review_memory_service.clear_repository_memory(
            db=db,
            repository_id=repo.id,
        )
        return ClearMemoryResponse(
            repository_id=repo.id,
            deleted_count=count,
            message=f"Cleared {count} review memory record(s).",
        )
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to clear repository review memory.",
        ) from exc
