import json
import logging
from dataclasses import dataclass
from typing import Any

from redis.exceptions import RedisError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.models import (
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    User,
)
from app.services.redis_service import get_redis_client

logger = logging.getLogger(__name__)

PERM_REPO_READ = "repo:read"
PERM_REPO_SETTINGS = "repo:settings"
PERM_REPO_ARCHIVE = "repo:archive"
PERM_REPO_TRANSFER = "repo:transfer"
PERM_MEMBER_READ = "member:read"
PERM_MEMBER_INVITE = "member:invite"
PERM_MEMBER_MANAGE = "member:manage"
PERM_PR_READ = "pr:read"
PERM_PR_PUBLISH = "pr:publish"
PERM_REVIEW_READ = "review:read"
PERM_REVIEW_RUN = "review:run"
PERM_TEST_RUN = "test:run"
PERM_MEMORY_READ = "memory:read"
PERM_MEMORY_WRITE = "memory:write"
PERM_MEMORY_CLEAR = "memory:clear"
PERM_INTELLIGENCE_READ = "intelligence:read"
PERM_JOB_READ = "job:read"
PERM_JOB_CANCEL = "job:cancel"

ALL_REPO_PERMISSIONS: frozenset[str] = frozenset({
    PERM_REPO_READ,
    PERM_REPO_SETTINGS,
    PERM_REPO_ARCHIVE,
    PERM_REPO_TRANSFER,
    PERM_MEMBER_READ,
    PERM_MEMBER_INVITE,
    PERM_MEMBER_MANAGE,
    PERM_PR_READ,
    PERM_PR_PUBLISH,
    PERM_REVIEW_READ,
    PERM_REVIEW_RUN,
    PERM_TEST_RUN,
    PERM_MEMORY_READ,
    PERM_MEMORY_WRITE,
    PERM_MEMORY_CLEAR,
    PERM_INTELLIGENCE_READ,
    PERM_JOB_READ,
    PERM_JOB_CANCEL,
})

READ_ONLY_REPO_PERMISSIONS: frozenset[str] = frozenset({
    PERM_REPO_READ,
    PERM_MEMBER_READ,
    PERM_PR_READ,
    PERM_REVIEW_READ,
    PERM_MEMORY_READ,
    PERM_INTELLIGENCE_READ,
    PERM_JOB_READ,
})

_BASE_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "owner": ALL_REPO_PERMISSIONS,
    "developer": frozenset({
        PERM_REPO_READ,
        PERM_MEMBER_READ,
        PERM_PR_READ,
        PERM_REVIEW_READ,
        PERM_REVIEW_RUN,
        PERM_TEST_RUN,
        PERM_MEMORY_READ,
        PERM_MEMORY_WRITE,
        PERM_INTELLIGENCE_READ,
        PERM_JOB_READ,
        PERM_JOB_CANCEL,
    }),
    "viewer": frozenset({
        PERM_REPO_READ,
        PERM_PR_READ,
        PERM_REVIEW_READ,
        PERM_MEMORY_READ,
        PERM_INTELLIGENCE_READ,
        PERM_JOB_READ,
    }),
}

_PERM_CACHE_TTL_SECONDS = 90


@dataclass(slots=True)
class RepoAccessResolution:
    """Resolved authorization snapshot for a (user, repository) pair."""

    user_id: int
    organization_id: int
    repository_id: int
    org_status: str
    org_member_status: str
    repo_status: str
    role: str
    permissions: frozenset[str]


class AuthorizationService:
    """Central deny-by-default RBAC resolver with Redis caching and safe invalidation."""

    @staticmethod
    def resolve_repo_permissions(
        *,
        role: str,
        repo_settings: dict[str, Any] | None = None,
    ) -> frozenset[str]:
        """Resolve canonical permission set for a repository role and repository settings."""
        norm_role = (role or "").strip().lower()
        base = _BASE_ROLE_PERMISSIONS.get(norm_role)
        if base is None:
            return frozenset()
        if norm_role == "developer" and bool(
            (repo_settings or {}).get("allow_developer_pr_publish", False)
        ):
            return base | {PERM_PR_PUBLISH}
        return base

    @staticmethod
    def _cache_key(repository_id: int, user_id: int) -> str:
        return f"codesentinel:perm:repo:{repository_id}:user:{user_id}"

    def invalidate_repo_permission(
        self,
        *,
        repository_id: int,
        user_id: int | None = None,
    ) -> None:
        """Invalidate cached permission entries for a repository/user."""
        client = None
        try:
            client = get_redis_client()
            if user_id is not None:
                client.delete(self._cache_key(repository_id, user_id))
            else:
                pattern = f"codesentinel:perm:repo:{repository_id}:user:*"
                keys = list(client.scan_iter(match=pattern, count=100))
                if keys:
                    client.delete(*keys)
        except (RedisError, RuntimeError):
            logger.debug("Skipping Redis permission cache invalidation for repo=%s", repository_id)
        finally:
            if client is not None:
                client.close()

    def invalidate_org_permissions(self, db: Session, *, organization_id: int) -> None:
        """Invalidate cached permissions for all repositories in an organization."""
        repo_ids = list(
            db.scalars(
                select(Repository.id).where(Repository.organization_id == organization_id)
            ).all()
        )
        for repo_id in repo_ids:
            self.invalidate_repo_permission(repository_id=int(repo_id))

    def _read_cache(self, repository_id: int, user_id: int) -> RepoAccessResolution | None:
        client = None
        try:
            client = get_redis_client()
            raw = client.get(self._cache_key(repository_id, user_id))
            if not raw:
                return None
            data = json.loads(raw)
            return RepoAccessResolution(
                user_id=user_id,
                organization_id=int(data["organization_id"]),
                repository_id=repository_id,
                org_status=str(data["org_status"]),
                org_member_status=str(data["org_member_status"]),
                repo_status=str(data["repo_status"]),
                role=str(data["role"]),
                permissions=frozenset(data.get("permissions") or []),
            )
        except (RedisError, RuntimeError, ValueError, KeyError, TypeError):
            return None
        finally:
            if client is not None:
                client.close()

    def _write_cache(self, resolution: RepoAccessResolution) -> None:
        client = None
        try:
            client = get_redis_client()
            payload = json.dumps({
                "organization_id": resolution.organization_id,
                "org_status": resolution.org_status,
                "org_member_status": resolution.org_member_status,
                "repo_status": resolution.repo_status,
                "role": resolution.role,
                "permissions": sorted(resolution.permissions),
            })
            client.setex(
                self._cache_key(resolution.repository_id, resolution.user_id),
                _PERM_CACHE_TTL_SECONDS,
                payload,
            )
        except (RedisError, RuntimeError):
            pass
        finally:
            if client is not None:
                client.close()

    def resolve_user_repo_access(
        self,
        db: Session,
        *,
        user_id: int,
        repository_id: int,
        use_cache: bool = True,
    ) -> RepoAccessResolution:
        """Resolve effective repository access for (user_id, repository_id) using deny-by-default."""
        if use_cache:
            cached = self._read_cache(repository_id, user_id)
            if cached is not None:
                self._validate_resolution_status(cached)
                return cached

        row = db.execute(
            select(Repository, Organization, OrganizationMember, RepositoryMember, User)
            .join(Organization, Organization.id == Repository.organization_id)
            .join(
                OrganizationMember,
                (OrganizationMember.organization_id == Organization.id)
                & (OrganizationMember.user_id == user_id),
            )
            .join(
                RepositoryMember,
                (RepositoryMember.repository_id == Repository.id)
                & (RepositoryMember.user_id == user_id),
            )
            .join(User, User.id == user_id)
            .where(Repository.id == repository_id)
        ).first()

        if row is None:
            raise LookupError("Repository not found.")

        repo, org, org_member, repo_member, user = row
        if not user.is_active:
            raise PermissionError("User account is deactivated.")

        permissions = self.resolve_repo_permissions(
            role=repo_member.role,
            repo_settings=repo.settings,
        )
        resolution = RepoAccessResolution(
            user_id=user_id,
            organization_id=org.id,
            repository_id=repo.id,
            org_status=org.status,
            org_member_status=org_member.status,
            repo_status=repo.status,
            role=repo_member.role,
            permissions=permissions,
        )
        self._validate_resolution_status(resolution)
        if use_cache:
            self._write_cache(resolution)
        return resolution

    @staticmethod
    def _validate_resolution_status(resolution: RepoAccessResolution) -> None:
        if resolution.org_status == "deleted" or resolution.repo_status == "disconnected":
            raise LookupError("Repository not found.")
        if resolution.org_status != "active":
            raise PermissionError("Organization is currently suspended.")
        if resolution.org_member_status != "active":
            raise PermissionError("Organization membership is suspended.")

    def check_repo_permission(
        self,
        db: Session,
        *,
        user_id: int,
        repository_id: int,
        permission: str,
        require_active_repo: bool = False,
        use_cache: bool = True,
    ) -> RepoAccessResolution:
        """Verify user holds a specific repository permission, raising LookupError or PermissionError."""
        resolution = self.resolve_user_repo_access(
            db,
            user_id=user_id,
            repository_id=repository_id,
            use_cache=use_cache,
        )
        if require_active_repo and resolution.repo_status != "active":
            raise PermissionError(f"Repository is currently {resolution.repo_status}.")
        if permission not in resolution.permissions:
            raise PermissionError(
                f"Insufficient permissions: '{permission}' is required for this repository."
            )
        return resolution

    def get_effective_permissions_snapshot(
        self,
        db: Session,
        *,
        user: User,
    ) -> dict[str, Any]:
        """Compute full effective platform, organization, and repository permissions for user."""
        org_rows = db.execute(
            select(OrganizationMember.organization_id, OrganizationMember.role)
            .join(Organization, Organization.id == OrganizationMember.organization_id)
            .where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.status == "active",
                Organization.status == "active",
            )
        ).all()
        organizations = {int(org_id): str(role) for org_id, role in org_rows}

        repo_rows = db.execute(
            select(Repository, RepositoryMember.role)
            .join(Organization, Organization.id == Repository.organization_id)
            .join(
                OrganizationMember,
                (OrganizationMember.organization_id == Organization.id)
                & (OrganizationMember.user_id == user.id),
            )
            .join(
                RepositoryMember,
                (RepositoryMember.repository_id == Repository.id)
                & (RepositoryMember.user_id == user.id),
            )
            .where(
                Organization.status == "active",
                OrganizationMember.status == "active",
                Repository.status != "disconnected",
            )
        ).all()

        repositories: dict[int, dict[str, Any]] = {}
        for repo, role in repo_rows:
            perms = sorted(
                self.resolve_repo_permissions(role=str(role), repo_settings=repo.settings)
            )
            repositories[int(repo.id)] = {
                "organization_id": int(repo.organization_id),
                "role": str(role),
                "status": str(repo.status),
                "permissions": perms,
            }

        return {
            "user_id": user.id,
            "username": user.username,
            "platform_role": user.platform_role,
            "is_super_admin": user.platform_role == "super_admin",
            "organizations": organizations,
            "repositories": repositories,
        }



    def accessible_repository_filter(
        self,
        *,
        user_id: int,
        organization_id: int | None = None,
    ):
        """Return a SQLAlchemy filter matching multi-tenant and legacy repositories accessible to user_id."""
        mt_repo_ids = (
            select(Repository.id)
            .join(Organization, Organization.id == Repository.organization_id)
            .join(
                OrganizationMember,
                (OrganizationMember.organization_id == Organization.id)
                & (OrganizationMember.user_id == user_id),
            )
            .join(
                RepositoryMember,
                (RepositoryMember.repository_id == Repository.id)
                & (RepositoryMember.user_id == user_id),
            )
            .where(
                Organization.status == "active",
                OrganizationMember.status == "active",
                Repository.status != "disconnected",
                *(
                    [Repository.organization_id == organization_id]
                    if organization_id is not None
                    else []
                ),
            )
        )
        if organization_id is not None:
            return Repository.id.in_(mt_repo_ids)
        return or_(
            Repository.id.in_(mt_repo_ids),
            and_(
                Repository.organization_id.is_(None),
                Repository.user_id == user_id,
                Repository.status != "disconnected",
            ),
        )

    def resolve_repo_for_request(
        self,
        db: Session,
        *,
        user: User,
        repository_id: int | None = None,
        full_name: str | None = None,
        permission: str,
        require_active_repo: bool = False,
        legacy_missing_as_permission_error: bool = False,
    ) -> tuple[Repository | None, RepoAccessResolution | None]:
        """Resolve and authorize a target repository across multi-tenant RBAC and legacy repos."""
        repo: Repository | None = None
        if repository_id is not None:
            repo = db.get(Repository, repository_id)
            if repo is None:
                return None, None
        elif full_name and full_name.strip():
            norm = full_name.strip().lower()
            repo = db.scalar(
                select(Repository).where(
                    Repository.organization_id.is_not(None),
                    Repository.status != "disconnected",
                    func.lower(Repository.full_name) == norm,
                )
            )
            if repo is None:
                repo = db.scalar(
                    select(Repository).where(
                        Repository.organization_id.is_(None),
                        Repository.user_id == user.id,
                        Repository.status != "disconnected",
                        func.lower(Repository.full_name) == norm,
                    )
                )
            if repo is None:
                repo = db.scalar(
                    select(Repository).where(
                        Repository.organization_id.is_(None),
                        Repository.status != "disconnected",
                        func.lower(Repository.full_name) == norm,
                    )
                )
            if repo is None:
                return None, None
        else:
            return None, None

        if repo.organization_id is not None:
            resolution = self.check_repo_permission(
                db,
                user_id=user.id,
                repository_id=repo.id,
                permission=permission,
                require_active_repo=require_active_repo,
            )
            return repo, resolution

        if repo.status == "disconnected":
            raise LookupError("Repository not found.")
        if repo.user_id != user.id:
            if legacy_missing_as_permission_error:
                raise PermissionError("Not authorized to access this repository.")
            raise LookupError("Repository not found.")
        if permission not in READ_ONLY_REPO_PERMISSIONS and user.role not in ("admin", "developer"):
            raise PermissionError("Insufficient permissions for this operation.")
        return repo, None

authorization_service = AuthorizationService()
