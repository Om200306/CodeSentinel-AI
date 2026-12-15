from datetime import UTC, datetime

from github.GithubException import GithubException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Repository, User
from app.services.github_service import github_services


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
        avatar_url: str | None = None,
        encrypted_github_token: str | None = None,
        record_login: bool = False,
    ) -> User:
        """Register or update a GitHub user from verified identity metadata."""
        is_bootstrap_admin = username.strip().lower() in settings.bootstrap_admin_set

        def _sync_fields(target: User) -> bool:
            changed = False
            if target.username != username:
                target.username = username
                changed = True
            if email is not None and target.email != email:
                target.email = email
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
            if is_bootstrap_admin and target.role != "admin":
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
                    avatar_url=avatar_url,
                    role="admin" if is_bootstrap_admin else "developer",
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


repository_service = RepositoryService()
