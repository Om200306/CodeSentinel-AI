from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    VALID_ORGANIZATION_STATUSES,
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    User,
)
from app.services.audit_service import audit_service


class OrganizationService:
    """Service for Super Admin organization management and member-scoped org queries."""

    @staticmethod
    def _record_audit(
        db: Session,
        *,
        actor_user_id: int | None,
        organization_id: int,
        action: str,
        target_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        audit_service.record_audit_event(
            db,
            actor_user_id=actor_user_id,
            organization_id=organization_id,
            repository_id=None,
            action=action,
            target_type="organization",
            target_id=target_id,
            metadata=metadata,
        )

    def create_organization(
        self,
        db: Session,
        *,
        name: str,
        slug: str,
        created_by_user: User,
        settings: dict[str, Any] | None = None,
    ) -> Organization:
        """Create a new active organization (Super Admin operation)."""
        norm_slug = slug.strip().lower()
        existing = db.scalar(select(Organization).where(Organization.slug == norm_slug))
        if existing is not None:
            raise ValueError(f"Organization slug '{norm_slug}' is already in use.")

        org = Organization(
            name=name.strip(),
            slug=norm_slug,
            status="active",
            created_by_user_id=created_by_user.id,
            settings=dict(settings or {}),
        )
        try:
            db.add(org)
            db.flush()
            self._record_audit(
                db,
                actor_user_id=created_by_user.id,
                organization_id=org.id,
                action="org.created",
                target_id=str(org.id),
                metadata={"name": org.name, "slug": org.slug},
            )
            db.commit()
            db.refresh(org)
            return org
        except IntegrityError as exc:
            db.rollback()
            raise ValueError(f"Organization slug '{norm_slug}' is already in use.") from exc
        except Exception:
            db.rollback()
            raise

    def list_all_organizations(
        self,
        db: Session,
        *,
        status: str | None = None,
        query: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Organization], int]:
        """List all platform organizations with optional status and text filters (Super Admin)."""
        filters = []
        if status is not None:
            norm_status = status.strip().lower()
            if norm_status not in VALID_ORGANIZATION_STATUSES:
                raise ValueError(f"Unsupported organization status filter: {status}")
            filters.append(Organization.status == norm_status)

        if query and query.strip():
            pattern = f"%{query.strip().lower()}%"
            filters.append(
                or_(
                    func.lower(Organization.name).like(pattern),
                    func.lower(Organization.slug).like(pattern),
                )
            )

        total = int(db.scalar(select(func.count(Organization.id)).where(*filters)) or 0)
        items = list(
            db.scalars(
                select(Organization)
                .where(*filters)
                .order_by(Organization.created_at.desc(), Organization.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, total

    def update_organization(
        self,
        db: Session,
        *,
        org_id: int,
        actor_user: User,
        name: str | None = None,
        settings: dict[str, Any] | None = None,
    ) -> Organization:
        """Update organization metadata/settings (Super Admin)."""
        org = db.get(Organization, org_id)
        if org is None:
            raise LookupError("Organization not found.")
        if org.status == "deleted":
            raise RuntimeError("Deleted organizations cannot be modified.")

        changed: dict[str, Any] = {}
        if name is not None and name.strip() != org.name:
            changed["name"] = {"from": org.name, "to": name.strip()}
            org.name = name.strip()
        if settings is not None:
            changed["settings_keys"] = sorted(settings.keys())
            org.settings = dict(settings)
        org.updated_at = datetime.now(UTC)

        try:
            if changed:
                self._record_audit(
                    db,
                    actor_user_id=actor_user.id,
                    organization_id=org.id,
                    action="org.updated",
                    target_id=str(org.id),
                    metadata=changed,
                )
            db.commit()
            db.refresh(org)
            return org
        except Exception:
            db.rollback()
            raise

    def update_organization_status(
        self,
        db: Session,
        *,
        org_id: int,
        new_status: str,
        actor_user: User,
    ) -> Organization:
        """Activate or suspend an organization (Super Admin)."""
        norm_status = new_status.strip().lower()
        if norm_status not in {"active", "suspended"}:
            raise ValueError(f"Unsupported organization status transition: {new_status}")

        org = db.get(Organization, org_id)
        if org is None:
            raise LookupError("Organization not found.")
        if org.status == "deleted":
            raise RuntimeError("Deleted organizations cannot be reactivated or suspended.")

        previous_status = org.status
        org.status = norm_status
        org.updated_at = datetime.now(UTC)

        try:
            if previous_status != norm_status:
                self._record_audit(
                    db,
                    actor_user_id=actor_user.id,
                    organization_id=org.id,
                    action="org.status_changed",
                    target_id=str(org.id),
                    metadata={"from": previous_status, "to": norm_status},
                )
            db.commit()
            db.refresh(org)
            if previous_status != norm_status:
                from app.services.authorization_service import authorization_service

                authorization_service.invalidate_org_permissions(db, organization_id=org.id)
            return org
        except Exception:
            db.rollback()
            raise

    def get_active_org_and_membership(
        self,
        db: Session,
        *,
        org_id: int,
        user_id: int,
    ) -> tuple[Organization, OrganizationMember]:
        """Verify organization exists, is active, and user has an active membership."""
        org = db.get(Organization, org_id)
        if org is None or org.status == "deleted":
            raise LookupError("Organization not found.")

        membership = db.scalar(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.user_id == user_id,
            )
        )
        if membership is None:
            raise LookupError("Organization not found.")
        if org.status != "active":
            raise PermissionError("Organization is currently suspended.")
        if membership.status != "active":
            raise PermissionError("Organization membership is suspended.")
        return org, membership

    def list_user_organizations(
        self,
        db: Session,
        *,
        user_id: int,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """List active organizations accessible to user_id with role and repo counts."""
        base_filter = (
            OrganizationMember.user_id == user_id,
            OrganizationMember.status == "active",
            Organization.status == "active",
        )
        total = int(
            db.scalar(
                select(func.count(Organization.id))
                .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
                .where(*base_filter)
            )
            or 0
        )
        rows = db.execute(
            select(Organization, OrganizationMember.role)
            .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
            .where(*base_filter)
            .order_by(Organization.name.asc(), Organization.id.asc())
            .limit(limit)
            .offset(offset)
        ).all()

        org_ids = [org.id for org, _role in rows]
        repo_counts: dict[int, int] = {}
        if org_ids:
            count_rows = db.execute(
                select(RepositoryMember.organization_id, func.count(RepositoryMember.id))
                .join(Repository, Repository.id == RepositoryMember.repository_id)
                .where(
                    RepositoryMember.user_id == user_id,
                    RepositoryMember.organization_id.in_(org_ids),
                    Repository.status == "active",
                )
                .group_by(RepositoryMember.organization_id)
            ).all()
            repo_counts = {int(oid): int(cnt) for oid, cnt in count_rows}

        items = [
            {
                "org": org,
                "my_org_role": role,
                "accessible_repository_count": repo_counts.get(org.id, 0),
            }
            for org, role in rows
        ]
        return items, total

    def get_organization_summary_counts(
        self,
        db: Session,
        *,
        org_id: int,
        user_id: int,
    ) -> tuple[int, int]:
        """Return (active_member_count, accessible_repository_count) for an org."""
        member_count = int(
            db.scalar(
                select(func.count(OrganizationMember.id)).where(
                    OrganizationMember.organization_id == org_id,
                    OrganizationMember.status == "active",
                )
            )
            or 0
        )
        repo_count = int(
            db.scalar(
                select(func.count(RepositoryMember.id))
                .join(Repository, Repository.id == RepositoryMember.repository_id)
                .where(
                    RepositoryMember.organization_id == org_id,
                    RepositoryMember.user_id == user_id,
                    Repository.status == "active",
                )
            )
            or 0
        )
        return member_count, repo_count

    def list_organization_members(
        self,
        db: Session,
        *,
        org_id: int,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """List active members of an organization."""
        filters = (
            OrganizationMember.organization_id == org_id,
            OrganizationMember.status == "active",
            User.is_active.is_(True),
        )
        total = int(
            db.scalar(
                select(func.count(OrganizationMember.id))
                .join(User, User.id == OrganizationMember.user_id)
                .where(*filters)
            )
            or 0
        )
        rows = db.execute(
            select(OrganizationMember, User)
            .join(User, User.id == OrganizationMember.user_id)
            .where(*filters)
            .order_by(OrganizationMember.joined_at.asc(), OrganizationMember.id.asc())
            .limit(limit)
            .offset(offset)
        ).all()

        items = [
            {
                "id": member.id,
                "organization_id": member.organization_id,
                "user_id": user.id,
                "username": user.username,
                "email": user.email,
                "avatar_url": user.avatar_url,
                "role": member.role,
                "status": member.status,
                "joined_at": member.joined_at,
            }
            for member, user in rows
        ]
        return items, total

    def list_user_organization_repositories(
        self,
        db: Session,
        *,
        org_id: int,
        user_id: int,
        status: str | None = "active",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[Repository, str]], int]:
        """List repositories in org_id where user_id holds an explicit RepositoryMember role."""
        filters = [
            Repository.organization_id == org_id,
            RepositoryMember.organization_id == org_id,
            RepositoryMember.user_id == user_id,
        ]
        if status is not None:
            filters.append(Repository.status == status.strip().lower())

        total = int(
            db.scalar(
                select(func.count(Repository.id))
                .join(RepositoryMember, RepositoryMember.repository_id == Repository.id)
                .where(*filters)
            )
            or 0
        )
        rows = db.execute(
            select(Repository, RepositoryMember.role)
            .join(RepositoryMember, RepositoryMember.repository_id == Repository.id)
            .where(*filters)
            .order_by(Repository.created_at.desc(), Repository.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()
        return [(repo, str(role)) for repo, role in rows], total


organization_service = OrganizationService()
