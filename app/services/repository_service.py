from datetime import UTC, datetime
from typing import Any

from github.GithubException import GithubException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    VALID_REPOSITORY_STATUSES,
    BackgroundJob,
    GitHubInstallation,
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    User,
)
from app.services.audit_service import audit_service
from app.services.authorization_service import authorization_service
from app.services.github_app_service import github_app_service
from app.services.github_service import (
    GitHubTokenMissingError,
    github_services,
    github_token_scope,
)


class RepositoryService:
    """Service for registering and updating GitHub users and repositories."""

    def register_user(self, db: Session) -> User:
        """Register or update the authenticated GitHub user without duplicates."""
        try:
            user_data = github_services.get_authenticated_user()
        except GithubException as exc:
            raise RuntimeError(
                f"Failed to fetch authenticated GitHub user: {exc.data}"
            ) from exc

        return self.register_user_from_identity(
            db=db,
            github_user_id=user_data["github_user_id"],
            username=user_data["username"],
            email=user_data.get("email"),
            avatar_url=user_data.get("avatar_url"),
        )

    def register_user_from_identity(
        self,
        db: Session,
        github_user_id: int,
        username: str,
        *,
        email: str | None = None,
        email_verified: bool | None = None,
        avatar_url: str | None = None,
        encrypted_github_token: str | None = None,
        record_login: bool = False,
    ) -> User:
        """Register or update a GitHub user from verified identity metadata."""
        # Once centralized Admin approval is configured, GitHub login must never auto-elevate.
        is_bootstrap_admin = (
            not (settings.ADMIN_VERIFICATION_EMAIL_ID or "").strip()
            and settings.is_bootstrap_super_admin(
                github_user_id=github_user_id,
                username=username,
            )
        )

        def _sync_fields(target: User) -> bool:
            changed = False
            if target.username != username:
                target.username = username
                changed = True
            if email is not None and target.email != email:
                target.email = email
                changed = True
            if email_verified is not None and target.email_verified != email_verified:
                target.email_verified = email_verified
                changed = True
            if avatar_url is not None and target.avatar_url != avatar_url:
                target.avatar_url = avatar_url
                changed = True
            if (
                encrypted_github_token is not None
                and target.encrypted_github_token != encrypted_github_token
            ):
                target.encrypted_github_token = encrypted_github_token
                changed = True
            if (
                is_bootstrap_admin
                and getattr(target, "auth_policy", "github_oauth") != "passkey_only"
                and target.platform_role != "super_admin"
            ):
                target.platform_role = "super_admin"
                changed = True
            if (
                is_bootstrap_admin
                and getattr(target, "auth_policy", "github_oauth") != "passkey_only"
                and target.role != "admin"
            ):
                target.role = "admin"
                changed = True
            if record_login:
                target.last_login_at = datetime.now(UTC)
                changed = True
            return changed

        try:
            user = db.scalar(
                select(User).where(User.github_user_id == github_user_id)
            )
            if user is None:
                user = User(
                    github_user_id=github_user_id,
                    username=username,
                    email=email,
                    email_verified=bool(email_verified) if email_verified is not None else False,
                    avatar_url=avatar_url,
                    role="admin" if is_bootstrap_admin else "developer",
                    platform_role="super_admin" if is_bootstrap_admin else "user",
                    is_active=True,
                    encrypted_github_token=encrypted_github_token,
                    last_login_at=datetime.now(UTC) if record_login else None,
                )
                db.add(user)
                db.commit()
                db.refresh(user)
                return user

            if _sync_fields(user):
                db.commit()
                db.refresh(user)

            return user
        except IntegrityError:
            db.rollback()
            existing = db.scalar(
                select(User).where(User.github_user_id == github_user_id)
            )
            if existing is None:
                raise
            if _sync_fields(existing):
                db.commit()
                db.refresh(existing)
            return existing
        except Exception:
            db.rollback()
            raise

    def register_repository(
        self,
        db: Session,
        owner: str,
        repo_name: str,
        user: User | None = None,
    ) -> Repository:
        """Register or update a GitHub repository using authenticated GitHub API data."""
        owner_user = user or self.register_user(db)

        try:
            repo_data = github_services.get_repo_detail(owner, repo_name)
        except GithubException as exc:
            if exc.status == 404:
                raise LookupError(
                    f"GitHub repository not found: {owner}/{repo_name}"
                ) from exc
            raise RuntimeError(
                f"GitHub API error while fetching repository: {exc.data}"
            ) from exc

        github_repo_id = repo_data["github_repo_id"]
        name = repo_data["name"]
        full_name = repo_data["full_name"]
        html_url = repo_data["url"]

        try:
            repository = self._find_existing_repository(
                db=db,
                user_id=owner_user.id,
                github_repo_id=github_repo_id,
                full_name=full_name,
            )
            if repository is None:
                repository = Repository(
                    user_id=owner_user.id,
                    github_repo_id=github_repo_id,
                    name=name,
                    full_name=full_name,
                    html_url=html_url,
                )
                db.add(repository)
                db.commit()
                db.refresh(repository)
                return repository

            self._update_repository_fields(
                repository=repository,
                github_repo_id=github_repo_id,
                name=name,
                full_name=full_name,
                html_url=html_url,
            )
            db.commit()
            db.refresh(repository)
            return repository
        except IntegrityError:
            db.rollback()
            existing = self._find_existing_repository(
                db=db,
                user_id=owner_user.id,
                github_repo_id=github_repo_id,
                full_name=full_name,
            )
            if existing is None:
                raise
            self._update_repository_fields(
                repository=existing,
                github_repo_id=github_repo_id,
                name=name,
                full_name=full_name,
                html_url=html_url,
            )
            db.commit()
            db.refresh(existing)
            return existing
        except Exception:
            db.rollback()
            raise

    def get_repository_by_id(
        self,
        db: Session,
        repository_id: int,
        user_id: int | None = None,
    ) -> Repository | None:
        """Fetch a registered repository by primary key, optionally scoped to an owner."""
        stmt = select(Repository).where(Repository.id == repository_id)
        if user_id is not None:
            stmt = stmt.where(Repository.user_id == user_id)
        return db.scalar(stmt)

    def get_repository_by_github_id(
        self,
        db: Session,
        github_repo_id: int,
        user_id: int | None = None,
    ) -> Repository | None:
        """Fetch a registered repository by GitHub repository ID."""
        stmt = select(Repository).where(Repository.github_repo_id == github_repo_id)
        if user_id is not None:
            stmt = stmt.where(Repository.user_id == user_id)
        return db.scalar(stmt)

    def get_repository_by_full_name(
        self,
        db: Session,
        full_name: str,
        user_id: int,
    ) -> Repository | None:
        """Fetch a registered repository by owner/repo full_name scoped to an owner."""
        return db.scalar(
            select(Repository).where(
                Repository.user_id == user_id,
                Repository.full_name == full_name.strip(),
            )
        )

    @staticmethod
    def _find_existing_repository(
        db: Session,
        user_id: int,
        github_repo_id: int,
        full_name: str,
    ) -> Repository | None:
        repository = db.scalar(
            select(Repository).where(
                Repository.user_id == user_id,
                Repository.github_repo_id == github_repo_id,
            )
        )
        if repository is not None:
            return repository

        return db.scalar(
            select(Repository).where(
                Repository.user_id == user_id,
                Repository.full_name == full_name,
            )
        )

    @staticmethod
    def _update_repository_fields(
        repository: Repository,
        github_repo_id: int,
        name: str,
        full_name: str,
        html_url: str,
    ) -> None:
        repository.github_repo_id = github_repo_id
        repository.name = name
        repository.full_name = full_name
        repository.html_url = html_url

    # ------------------------------------------------------------------
    # Multi-tenant Organization & Repository RBAC operations (Phase 5)
    # ------------------------------------------------------------------

    @staticmethod
    def _record_repo_audit(
        db: Session,
        *,
        actor_user_id: int | None,
        organization_id: int,
        repository_id: int | None,
        action: str,
        target_type: str,
        target_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        audit_service.record_audit_event(
            db,
            actor_user_id=actor_user_id,
            organization_id=organization_id,
            repository_id=repository_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            metadata=metadata,
        )

    @staticmethod
    def _resolve_target_user(
        db: Session,
        *,
        user_id: int | None = None,
        github_username: str | None = None,
    ) -> User:
        target: User | None = None
        if user_id is not None:
            target = db.get(User, user_id)
        elif github_username and github_username.strip():
            norm = github_username.strip().lower()
            target = db.scalar(select(User).where(func.lower(User.username) == norm))
        if target is None:
            raise LookupError("Target user not found.")
        if not target.is_active:
            raise PermissionError("Target user account is deactivated.")
        return target

    @staticmethod
    def _ensure_active_org_member(
        db: Session,
        *,
        organization_id: int,
        user_id: int,
    ) -> OrganizationMember:
        existing = db.scalar(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == organization_id,
                OrganizationMember.user_id == user_id,
            )
        )
        if existing is not None:
            if existing.status != "active":
                raise PermissionError("Target user's organization membership is suspended.")
            return existing

        member = OrganizationMember(
            organization_id=organization_id,
            user_id=user_id,
            role="member",
            status="active",
        )
        db.add(member)
        db.flush()
        return member

    def connect_repository_to_organization(
        self,
        db: Session,
        *,
        org_id: int,
        owner: str,
        repo_name: str,
        actor_user: User,
        initial_owner_user_id: int | None = None,
        initial_owner_github_username: str | None = None,
        github_installation_id: int | None = None,
    ) -> tuple[Repository, Organization]:
        """Connect a GitHub repository into an active organization with exactly one owner."""
        org = db.get(Organization, org_id)
        if org is None or org.status == "deleted":
            raise LookupError("Organization not found.")
        if org.status != "active":
            raise PermissionError("Organization is currently suspended.")

        if initial_owner_user_id is not None or (
            initial_owner_github_username and initial_owner_github_username.strip()
        ):
            owner_user = self._resolve_target_user(
                db,
                user_id=initial_owner_user_id,
                github_username=initial_owner_github_username,
            )
        else:
            owner_user = actor_user
            if not owner_user.is_active:
                raise PermissionError("Owner user account is deactivated.")

        installation_pk: int | None = None
        if github_installation_id is not None:
            inst = db.scalar(
                select(GitHubInstallation).where(
                    GitHubInstallation.id == github_installation_id,
                    GitHubInstallation.organization_id == org.id,
                )
            )
            if inst is None or inst.status != "active":
                raise LookupError("Active GitHub installation not found for this organization.")
            installation_pk = inst.id

        try:
            if installation_pk is not None:
                inst_token = github_app_service.get_installation_access_token(
                    db,
                    installation_pk=installation_pk,
                    required_capability="metadata",
                    required_level="read",
                )
                with github_token_scope(inst_token):
                    repo_data = github_services.get_repo_detail(owner, repo_name)
            else:
                repo_data = github_services.get_repo_detail(owner, repo_name)
        except GitHubTokenMissingError as exc:
            raise GitHubTokenMissingError(
                "No GitHub authentication token is available for this session. "
                "Link and select a GitHub App installation for this organization before connecting a repository."
            ) from exc
        except GithubException as exc:
            if exc.status == 404:
                raise LookupError(
                    f"GitHub repository not found: {owner}/{repo_name}"
                ) from exc
            raise RuntimeError(
                f"GitHub API error while fetching repository: {exc.data}"
            ) from exc

        github_repo_id = int(repo_data["github_repo_id"])
        existing = db.scalar(
            select(Repository).where(
                Repository.github_repo_id == github_repo_id,
                Repository.status != "disconnected",
            )
        )
        if existing is not None:
            raise ValueError(
                f"GitHub repository '{repo_data['full_name']}' is already connected."
            )

        try:
            self._ensure_active_org_member(
                db,
                organization_id=org.id,
                user_id=owner_user.id,
            )

            now = datetime.now(UTC)
            repo = Repository(
                user_id=None,
                organization_id=org.id,
                owner_user_id=owner_user.id,
                github_installation_id=installation_pk,
                github_repo_id=github_repo_id,
                name=repo_data["name"],
                full_name=repo_data["full_name"],
                html_url=repo_data["url"],
                is_private=bool(repo_data.get("private", False)),
                status="active",
                settings={"allow_developer_pr_publish": False, "auto_review_prs": False},
                created_at=now,
                updated_at=now,
            )
            db.add(repo)
            db.flush()

            membership = RepositoryMember(
                organization_id=org.id,
                repository_id=repo.id,
                user_id=owner_user.id,
                role="owner",
                assigned_by_user_id=actor_user.id,
                created_at=now,
                updated_at=now,
            )
            db.add(membership)
            self._record_repo_audit(
                db,
                actor_user_id=actor_user.id,
                organization_id=org.id,
                repository_id=repo.id,
                action="repo.connected",
                target_type="repository",
                target_id=str(repo.id),
                metadata={
                    "full_name": repo.full_name,
                    "github_repo_id": repo.github_repo_id,
                    "owner_user_id": owner_user.id,
                },
            )
            db.commit()
            db.refresh(repo)
            return repo, org
        except IntegrityError as exc:
            db.rollback()
            raise ValueError(
                f"Failed to connect repository '{repo_data['full_name']}' due to conflict."
            ) from exc
        except Exception:
            db.rollback()
            raise

    def assign_initial_repository_owner(
        self,
        db: Session,
        *,
        org_id: int,
        repository_id: int,
        actor_user: User,
        target_user_id: int | None = None,
        target_github_username: str | None = None,
        previous_owner_new_role: str = "developer",
    ) -> tuple[RepositoryMember, User]:
        """Assign or reassign a repository owner inside an active org (Super Admin)."""
        if previous_owner_new_role not in {"developer", "viewer"}:
            raise ValueError("previous_owner_new_role must be 'developer' or 'viewer'.")

        org = db.get(Organization, org_id)
        if org is None or org.status == "deleted":
            raise LookupError("Organization not found.")
        if org.status != "active":
            raise PermissionError("Organization is currently suspended.")

        target_user = self._resolve_target_user(
            db,
            user_id=target_user_id,
            github_username=target_github_username,
        )

        try:
            repo = db.scalar(
                select(Repository)
                .where(Repository.id == repository_id)
                .with_for_update()
            )
            if (
                repo is None
                or repo.status == "disconnected"
                or (repo.organization_id is not None and repo.organization_id != org_id)
            ):
                raise LookupError("Repository not found in this organization.")

            adopting_legacy = repo.organization_id is None

            self._ensure_active_org_member(
                db,
                organization_id=org_id,
                user_id=target_user.id,
            )

            now = datetime.now(UTC)
            previous_owner_id = repo.owner_user_id

            if not adopting_legacy and previous_owner_id == target_user.id:
                existing_owner_row = db.scalar(
                    select(RepositoryMember).where(
                        RepositoryMember.repository_id == repo.id,
                        RepositoryMember.user_id == target_user.id,
                    )
                )
                if existing_owner_row is None:
                    existing_owner_row = RepositoryMember(
                        organization_id=org_id,
                        repository_id=repo.id,
                        user_id=target_user.id,
                        role="owner",
                        assigned_by_user_id=actor_user.id,
                        created_at=now,
                        updated_at=now,
                    )
                    db.add(existing_owner_row)
                    db.commit()
                    db.refresh(existing_owner_row)
                return existing_owner_row, target_user

            if adopting_legacy:
                # Attach the legacy repo to org_id and flush BEFORE inserting RepositoryMember
                # so composite FK fk_repo_members_org_repo (organization_id, repository_id) passes.
                repo.organization_id = org_id
                repo.owner_user_id = target_user.id
                repo.updated_at = now
                db.flush()
                db.execute(
                    update(BackgroundJob)
                    .where(
                        BackgroundJob.repository_id == repo.id,
                        BackgroundJob.organization_id.is_(None),
                    )
                    .values(organization_id=org_id)
                )

            current_owner_rows = list(
                db.scalars(
                    select(RepositoryMember)
                    .where(
                        RepositoryMember.repository_id == repo.id,
                        RepositoryMember.role == "owner",
                    )
                    .with_for_update()
                ).all()
            )
            for row in current_owner_rows:
                row.role = previous_owner_new_role
                row.updated_at = now
            db.flush()

            target_member = db.scalar(
                select(RepositoryMember)
                .where(
                    RepositoryMember.repository_id == repo.id,
                    RepositoryMember.user_id == target_user.id,
                )
                .with_for_update()
            )
            if target_member is None:
                target_member = RepositoryMember(
                    organization_id=org_id,
                    repository_id=repo.id,
                    user_id=target_user.id,
                    role="owner",
                    assigned_by_user_id=actor_user.id,
                    created_at=now,
                    updated_at=now,
                )
                db.add(target_member)
            else:
                target_member.role = "owner"
                target_member.assigned_by_user_id = actor_user.id
                target_member.updated_at = now

            repo.owner_user_id = target_user.id
            repo.updated_at = now

            audit_metadata: dict[str, Any] = {
                "previous_owner_user_id": previous_owner_id,
                "new_owner_user_id": target_user.id,
                "previous_owner_new_role": previous_owner_new_role,
            }
            if adopting_legacy:
                audit_metadata["legacy_repo_adopted"] = True

            self._record_repo_audit(
                db,
                actor_user_id=actor_user.id,
                organization_id=org_id,
                repository_id=repo.id,
                action="repo.owner_assigned",
                target_type="repository",
                target_id=str(repo.id),
                metadata=audit_metadata,
            )
            db.commit()
            db.refresh(target_member)
            authorization_service.invalidate_repo_permission(repository_id=repo.id)
            return target_member, target_user
        except Exception:
            db.rollback()
            raise

    def get_accessible_repository(
        self,
        db: Session,
        *,
        repository_id: int,
        user_id: int,
        allowed_roles: tuple[str, ...] | None = None,
        require_active_repo: bool = False,
    ) -> tuple[Repository, Organization, RepositoryMember]:
        """Resolve repository + active org + active membership, enforcing role if specified."""
        row = db.execute(
            select(
                Repository,
                Organization,
                OrganizationMember,
                RepositoryMember,
            )
            .select_from(Repository)
            .outerjoin(
                Organization,
                Organization.id == Repository.organization_id,
            )
            .outerjoin(
                OrganizationMember,
                (OrganizationMember.organization_id == Organization.id)
                & (OrganizationMember.user_id == user_id),
            )
            .join(
                RepositoryMember,
                (RepositoryMember.repository_id == Repository.id)
                & (RepositoryMember.user_id == user_id),
            )
            .where(Repository.id == repository_id)
        ).first()

        if row is None:
            raise LookupError("Repository not found.")

        repo, org, org_member, repo_member = row
        if org.status == "deleted" or repo.status == "disconnected":
            raise LookupError("Repository not found.")
        if org.status != "active":
            raise PermissionError("Organization is currently suspended.")
        if org_member.status != "active":
            raise PermissionError("Organization membership is suspended.")
        if require_active_repo and repo.status != "active":
            raise PermissionError(f"Repository is currently {repo.status}.")
        if allowed_roles is not None and repo_member.role not in allowed_roles:
            raise PermissionError("Insufficient repository permissions for this operation.")

        return repo, org, repo_member

    def list_user_accessible_repositories(
        self,
        db: Session,
        *,
        user_id: int,
        organization_id: int | None = None,
        role: str | None = None,
        status: str | None = "active",
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[tuple[Repository, Organization, str]], int]:
        """List repositories where user_id has an active org + repo membership."""
        filters = [
            RepositoryMember.user_id == user_id,
            OrganizationMember.user_id == user_id,
            OrganizationMember.status == "active",
            Organization.status == "active",
            Repository.status != "disconnected",
        ]
        if organization_id is not None:
            filters.append(Repository.organization_id == organization_id)
        if role is not None:
            filters.append(RepositoryMember.role == role.strip().lower())
        if status is not None:
            norm_status = status.strip().lower()
            if norm_status not in VALID_REPOSITORY_STATUSES:
                raise ValueError(f"Unsupported repository status filter: {status}")
            filters.append(Repository.status == norm_status)

        base_stmt = (
            select(Repository, Organization, RepositoryMember.role)
            .join(Organization, Organization.id == Repository.organization_id)
            .join(
                OrganizationMember,
                (OrganizationMember.organization_id == Organization.id)
                & (OrganizationMember.user_id == user_id),
            )
            .join(RepositoryMember, RepositoryMember.repository_id == Repository.id)
            .where(*filters)
        )

        total = int(db.scalar(select(func.count()).select_from(base_stmt.subquery())) or 0)
        rows = db.execute(
            base_stmt.order_by(Repository.created_at.desc(), Repository.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()
        return [(repo, org, str(repo_role)) for repo, org, repo_role in rows], total

    def update_repository_settings(
        self,
        db: Session,
        *,
        repository_id: int,
        actor_user: User,
        memory_enabled: bool | None = None,
        allow_developer_pr_publish: bool | None = None,
        auto_review_prs: bool | None = None,
    ) -> tuple[Repository, Organization, RepositoryMember]:
        """Update repository settings (Repository Owner only)."""
        repo, org, member = self.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user.id,
            allowed_roles=("owner",),
            require_active_repo=True,
        )

        changes: dict[str, Any] = {}
        new_settings = dict(repo.settings or {})
        if memory_enabled is not None and repo.memory_enabled != memory_enabled:
            changes["memory_enabled"] = {"from": repo.memory_enabled, "to": memory_enabled}
            repo.memory_enabled = memory_enabled
        if allow_developer_pr_publish is not None:
            prev = bool(new_settings.get("allow_developer_pr_publish", False))
            if prev != allow_developer_pr_publish:
                changes["allow_developer_pr_publish"] = {
                    "from": prev,
                    "to": allow_developer_pr_publish,
                }
            new_settings["allow_developer_pr_publish"] = allow_developer_pr_publish
        if auto_review_prs is not None:
            prev = bool(new_settings.get("auto_review_prs", False))
            if prev != auto_review_prs:
                changes["auto_review_prs"] = {"from": prev, "to": auto_review_prs}
            new_settings["auto_review_prs"] = auto_review_prs

        repo.settings = new_settings
        repo.updated_at = datetime.now(UTC)

        try:
            if changes:
                self._record_repo_audit(
                    db,
                    actor_user_id=actor_user.id,
                    organization_id=org.id,
                    repository_id=repo.id,
                    action="repo.settings_updated",
                    target_type="repository",
                    target_id=str(repo.id),
                    metadata=changes,
                )
            db.commit()
            db.refresh(repo)
            if changes:
                authorization_service.invalidate_repo_permission(repository_id=repo.id)
            return repo, org, member
        except Exception:
            db.rollback()
            raise

    def update_repository_lifecycle(
        self,
        db: Session,
        *,
        repository_id: int,
        actor_user: User,
        target_status: str,
        reason: str | None = None,
    ) -> tuple[Repository, Organization, RepositoryMember]:
        """Archive or disconnect a repository (Repository Owner only)."""
        if target_status not in {"archived", "disconnected"}:
            raise ValueError(f"Unsupported repository lifecycle status: {target_status}")

        repo, org, member = self.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user.id,
            allowed_roles=("owner",),
        )
        previous_status = repo.status
        repo.status = target_status
        repo.updated_at = datetime.now(UTC)

        try:
            self._record_repo_audit(
                db,
                actor_user_id=actor_user.id,
                organization_id=org.id,
                repository_id=repo.id,
                action=f"repo.{target_status}",
                target_type="repository",
                target_id=str(repo.id),
                metadata={"from": previous_status, "to": target_status, "reason": reason},
            )
            db.commit()
            db.refresh(repo)
            authorization_service.invalidate_repo_permission(repository_id=repo.id)
            return repo, org, member
        except Exception:
            db.rollback()
            raise

    def transfer_repository_ownership(
        self,
        db: Session,
        *,
        repository_id: int,
        current_owner_user: User,
        new_owner_user_id: int,
        previous_owner_new_role: str = "developer",
    ) -> dict[str, Any]:
        """Atomically transfer repository ownership to another active member of the same org."""
        if previous_owner_new_role not in {"developer", "viewer"}:
            raise ValueError("previous_owner_new_role must be 'developer' or 'viewer'.")

        try:
            repo = db.scalar(
                select(Repository)
                .where(Repository.id == repository_id)
                .with_for_update()
            )
            if repo is None or repo.status == "disconnected" or repo.organization_id is None:
                raise LookupError("Repository not found.")

            org = db.get(Organization, repo.organization_id)
            if org is None or org.status == "deleted":
                raise LookupError("Organization not found.")
            if org.status != "active":
                raise PermissionError("Organization is currently suspended.")
            if repo.status != "active":
                raise PermissionError(f"Repository is currently {repo.status}.")

            caller_repo_member = db.scalar(
                select(RepositoryMember).where(
                    RepositoryMember.repository_id == repo.id,
                    RepositoryMember.user_id == current_owner_user.id,
                )
            )
            if caller_repo_member is None:
                raise LookupError("Repository not found.")
            if repo.owner_user_id != current_owner_user.id:
                raise PermissionError("Only the active repository owner can transfer ownership.")
            if new_owner_user_id == current_owner_user.id:
                raise ValueError("Target user is already the repository owner.")

            caller_org_member = db.scalar(
                select(OrganizationMember).where(
                    OrganizationMember.organization_id == org.id,
                    OrganizationMember.user_id == current_owner_user.id,
                    OrganizationMember.status == "active",
                )
            )
            if caller_org_member is None:
                raise PermissionError("Current owner does not hold an active organization membership.")

            new_owner = db.get(User, new_owner_user_id)
            if new_owner is None or not new_owner.is_active:
                raise LookupError("Target owner user not found or inactive.")

            target_org_member = db.scalar(
                select(OrganizationMember).where(
                    OrganizationMember.organization_id == org.id,
                    OrganizationMember.user_id == new_owner.id,
                )
            )
            if target_org_member is None or target_org_member.status != "active":
                raise PermissionError(
                    "Target owner must be an active member of the same organization."
                )

            now = datetime.now(UTC)
            current_owner_member = db.scalar(
                select(RepositoryMember)
                .where(
                    RepositoryMember.repository_id == repo.id,
                    RepositoryMember.user_id == current_owner_user.id,
                )
                .with_for_update()
            )
            if current_owner_member is None or current_owner_member.role != "owner":
                raise PermissionError("Current owner membership record is invalid.")

            target_repo_member = db.scalar(
                select(RepositoryMember)
                .where(
                    RepositoryMember.repository_id == repo.id,
                    RepositoryMember.user_id == new_owner.id,
                )
                .with_for_update()
            )

            # Demote current owner BEFORE promoting new owner to satisfy uq_repo_single_owner per statement.
            current_owner_member.role = previous_owner_new_role
            current_owner_member.updated_at = now
            db.flush()

            if target_repo_member is None:
                target_repo_member = RepositoryMember(
                    organization_id=org.id,
                    repository_id=repo.id,
                    user_id=new_owner.id,
                    role="owner",
                    assigned_by_user_id=current_owner_user.id,
                    created_at=now,
                    updated_at=now,
                )
                db.add(target_repo_member)
            else:
                target_repo_member.role = "owner"
                target_repo_member.assigned_by_user_id = current_owner_user.id
                target_repo_member.updated_at = now

            repo.owner_user_id = new_owner.id
            repo.updated_at = now

            self._record_repo_audit(
                db,
                actor_user_id=current_owner_user.id,
                organization_id=org.id,
                repository_id=repo.id,
                action="repo.ownership_transferred",
                target_type="repository",
                target_id=str(repo.id),
                metadata={
                    "previous_owner_user_id": current_owner_user.id,
                    "previous_owner_new_role": previous_owner_new_role,
                    "new_owner_user_id": new_owner.id,
                },
            )
            db.commit()
            authorization_service.invalidate_repo_permission(repository_id=repo.id)
            return {
                "repository_id": repo.id,
                "organization_id": org.id,
                "previous_owner_user_id": current_owner_user.id,
                "previous_owner_new_role": previous_owner_new_role,
                "new_owner_user_id": new_owner.id,
                "transferred_at": now,
            }
        except Exception:
            db.rollback()
            raise

    def list_repository_members(
        self,
        db: Session,
        *,
        repository_id: int,
        actor_user_id: int,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """List repository members (allowed for Owner and Developer)."""
        repo, _org, _caller_member = self.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user_id,
            allowed_roles=("owner", "developer"),
        )

        filters = (
            RepositoryMember.repository_id == repo.id,
            RepositoryMember.organization_id == repo.organization_id,
            User.is_active.is_(True),
        )
        total = int(
            db.scalar(
                select(func.count(RepositoryMember.id))
                .join(User, User.id == RepositoryMember.user_id)
                .where(*filters)
            )
            or 0
        )
        rows = db.execute(
            select(RepositoryMember, User)
            .join(User, User.id == RepositoryMember.user_id)
            .where(*filters)
            .order_by(RepositoryMember.created_at.asc(), RepositoryMember.id.asc())
            .limit(limit)
            .offset(offset)
        ).all()

        items = [
            {
                "id": rm.id,
                "organization_id": rm.organization_id,
                "repository_id": rm.repository_id,
                "user_id": u.id,
                "username": u.username,
                "email": u.email,
                "avatar_url": u.avatar_url,
                "role": rm.role,
                "assigned_by_user_id": rm.assigned_by_user_id,
                "created_at": rm.created_at,
                "updated_at": rm.updated_at,
            }
            for rm, u in rows
        ]
        return items, total

    def update_repository_member_role(
        self,
        db: Session,
        *,
        repository_id: int,
        target_user_id: int,
        new_role: str,
        actor_user: User,
    ) -> dict[str, Any]:
        """Update a developer/viewer member role (Repository Owner only)."""
        if new_role not in {"developer", "viewer"}:
            raise ValueError("Repository member role can only be updated to 'developer' or 'viewer'.")

        repo, org, _caller = self.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user.id,
            allowed_roles=("owner",),
            require_active_repo=True,
        )

        target_member = db.scalar(
            select(RepositoryMember).where(
                RepositoryMember.repository_id == repo.id,
                RepositoryMember.user_id == target_user_id,
            )
        )
        if target_member is None:
            raise LookupError("Repository member not found.")
        if target_member.role == "owner" or target_user_id == repo.owner_user_id:
            raise ValueError("Cannot change the repository owner's role; transfer ownership instead.")

        target_user = db.get(User, target_user_id)
        if target_user is None:
            raise LookupError("User not found.")

        previous_role = target_member.role
        target_member.role = new_role
        target_member.assigned_by_user_id = actor_user.id
        target_member.updated_at = datetime.now(UTC)

        try:
            if previous_role != new_role:
                self._record_repo_audit(
                    db,
                    actor_user_id=actor_user.id,
                    organization_id=org.id,
                    repository_id=repo.id,
                    action="repo.member_role_updated",
                    target_type="repository_member",
                    target_id=str(target_member.id),
                    metadata={
                        "target_user_id": target_user_id,
                        "from": previous_role,
                        "to": new_role,
                    },
                )
            db.commit()
            db.refresh(target_member)
            authorization_service.invalidate_repo_permission(
                repository_id=repo.id, user_id=target_user_id
            )
            return {
                "id": target_member.id,
                "organization_id": target_member.organization_id,
                "repository_id": target_member.repository_id,
                "user_id": target_user.id,
                "username": target_user.username,
                "email": target_user.email,
                "avatar_url": target_user.avatar_url,
                "role": target_member.role,
                "assigned_by_user_id": target_member.assigned_by_user_id,
                "created_at": target_member.created_at,
                "updated_at": target_member.updated_at,
            }
        except Exception:
            db.rollback()
            raise

    def remove_repository_member(
        self,
        db: Session,
        *,
        repository_id: int,
        target_user_id: int,
        actor_user: User,
    ) -> None:
        """Remove a developer or viewer from a repository (Repository Owner only)."""
        repo, org, _caller = self.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user.id,
            allowed_roles=("owner",),
            require_active_repo=True,
        )

        target_member = db.scalar(
            select(RepositoryMember).where(
                RepositoryMember.repository_id == repo.id,
                RepositoryMember.user_id == target_user_id,
            )
        )
        if target_member is None:
            raise LookupError("Repository member not found.")
        if target_member.role == "owner" or target_user_id == repo.owner_user_id:
            raise ValueError("Cannot remove the active repository owner; transfer ownership first.")

        try:
            self._record_repo_audit(
                db,
                actor_user_id=actor_user.id,
                organization_id=org.id,
                repository_id=repo.id,
                action="repo.member_removed",
                target_type="repository_member",
                target_id=str(target_member.id),
                metadata={"removed_user_id": target_user_id, "previous_role": target_member.role},
            )
            db.delete(target_member)
            db.commit()
            authorization_service.invalidate_repo_permission(
                repository_id=repo.id, user_id=target_user_id
            )
        except Exception:
            db.rollback()
            raise


repository_service = RepositoryService()
