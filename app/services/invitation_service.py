import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    VALID_INVITATION_ROLES,
    VALID_INVITATION_STATUSES,
    Invitation,
    Organization,
    OrganizationMember,
    Repository,
    RepositoryMember,
    User,
)
from app.services.audit_service import audit_service
from app.services.authorization_service import authorization_service
from app.services.email_service import email_service
from app.services.repository_service import repository_service


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def hash_invitation_token(raw_token: str) -> str:
    """Compute SHA-256 hex digest of a raw invitation token."""
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()


def build_invitation_url(raw_token: str) -> str:
    base = (settings.FRONTEND_URL or "http://localhost:5173").strip().rstrip("/")
    return f"{base}/invitations/accept?token={raw_token}"


class InvitationService:
    """Service for secure, single-use repository invitations and onboarding."""

    @staticmethod
    def _record_audit(
        db: Session,
        *,
        actor_user_id: int | None,
        organization_id: int,
        repository_id: int,
        action: str,
        target_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        audit_service.record_audit_event(
            db,
            actor_user_id=actor_user_id,
            organization_id=organization_id,
            repository_id=repository_id,
            action=action,
            target_type="invitation",
            target_id=target_id,
            metadata=metadata,
        )

    @staticmethod
    def _verify_recipient_identity(
        invitation: Invitation,
        user: User,
    ) -> tuple[bool, str | None]:
        """Verify authenticated GitHub user matches the invitation target."""
        if invitation.invited_github_user_id is not None:
            if user.github_user_id == invitation.invited_github_user_id:
                return True, None
            return False, "Invitation is bound to a different GitHub user ID."

        if invitation.invited_github_username is not None:
            if user.username.strip().lower() == invitation.invited_github_username.strip().lower():
                return True, None
            return False, "Invitation is bound to a different GitHub username."

        if invitation.invited_email is not None:
            if not user.email_verified:
                return (
                    False,
                    "A verified primary email on your GitHub account is required to accept email invitations.",
                )
            if (user.email or "").strip().lower() == invitation.invited_email.strip().lower():
                return True, None
            return False, "Invitation email does not match your verified GitHub email."

        return False, "Invitation has no valid recipient target."

    def create_invitation(
        self,
        db: Session,
        *,
        repository_id: int,
        actor_user: User,
        role: str,
        github_username: str | None = None,
        email: str | None = None,
    ) -> tuple[Invitation, str, bool]:
        """Create a cryptographic single-use invitation (Repository Owner only)."""
        norm_role = role.strip().lower()
        if norm_role not in VALID_INVITATION_ROLES:
            raise ValueError("Invitations can only assign 'developer' or 'viewer' role.")

        repo, org, _owner_member = repository_service.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user.id,
            allowed_roles=("owner",),
            require_active_repo=True,
        )

        clean_username = github_username.strip() if github_username else None
        clean_email = email.strip().lower() if email else None
        if not clean_username and not clean_email:
            raise ValueError("Either github_username or email is required.")

        # Resolve existing user if already registered to prevent inviting current members
        existing_user: User | None = None
        if clean_username:
            existing_user = db.scalar(
                select(User).where(func.lower(User.username) == clean_username.lower())
            )
        elif clean_email:
            existing_user = db.scalar(
                select(User).where(
                    func.lower(User.email) == clean_email,
                    User.email_verified.is_(True),
                )
            )

        if existing_user is not None:
            if not existing_user.is_active:
                raise PermissionError("Target user account is deactivated.")
            existing_member = db.scalar(
                select(RepositoryMember).where(
                    RepositoryMember.repository_id == repo.id,
                    RepositoryMember.user_id == existing_user.id,
                )
            )
            if existing_member is not None:
                raise ValueError("Target user is already a member of this repository.")

        now = datetime.now(UTC)

        # Expire stale pending duplicates for the same recipient so fresh invite can succeed cleanly
        dup_filters = [
            Invitation.repository_id == repo.id,
            Invitation.status == "pending",
        ]
        target_clauses = []
        if clean_username:
            target_clauses.append(
                func.lower(Invitation.invited_github_username) == clean_username.lower()
            )
        if clean_email:
            target_clauses.append(func.lower(Invitation.invited_email) == clean_email)

        existing_pending = list(
            db.scalars(select(Invitation).where(*dup_filters, or_(*target_clauses))).all()
        )
        for pending in existing_pending:
            if _ensure_utc(pending.expires_at) <= now:
                pending.status = "expired"
            else:
                raise ValueError("An active pending invitation already exists for this recipient.")

        raw_token = secrets.token_urlsafe(32)
        expires_at = now + timedelta(days=max(1, int(settings.INVITATION_EXPIRE_DAYS)))

        invitation = Invitation(
            organization_id=org.id,
            repository_id=repo.id,
            role=norm_role,
            invited_github_username=clean_username,
            invited_github_user_id=existing_user.github_user_id if (existing_user and clean_username) else None,
            invited_email=clean_email,
            token_hash=hash_invitation_token(raw_token),
            status="pending",
            invited_by_user_id=actor_user.id,
            expires_at=expires_at,
            created_at=now,
        )

        try:
            db.add(invitation)
            db.flush()
            self._record_audit(
                db,
                actor_user_id=actor_user.id,
                organization_id=org.id,
                repository_id=repo.id,
                action="invitation.created",
                target_id=str(invitation.id),
                metadata={
                    "role": norm_role,
                    "invited_github_username": clean_username,
                    "invited_email": clean_email,
                },
            )
            db.commit()
            db.refresh(invitation)
        except IntegrityError as exc:
            db.rollback()
            raise ValueError("An active pending invitation already exists for this recipient.") from exc
        except Exception:
            db.rollback()
            raise

        invite_url = build_invitation_url(raw_token)
        email_dispatched = False
        if clean_email:
            email_dispatched = email_service.send_invitation_email(
                to_email=clean_email,
                organization_name=org.name,
                repository_full_name=repo.full_name,
                role=norm_role,
                inviter_username=actor_user.username,
                invitation_url=invite_url,
            )

        return invitation, invite_url, email_dispatched

    def list_repository_invitations(
        self,
        db: Session,
        *,
        repository_id: int,
        actor_user: User,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Invitation], int]:
        """List invitations for a repository (Repository Owner only)."""
        repo, _org, _owner = repository_service.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user.id,
            allowed_roles=("owner",),
        )
        filters = [Invitation.repository_id == repo.id]
        if status is not None:
            norm = status.strip().lower()
            if norm not in VALID_INVITATION_STATUSES:
                raise ValueError(f"Unsupported invitation status filter: {status}")
            filters.append(Invitation.status == norm)

        total = int(db.scalar(select(func.count(Invitation.id)).where(*filters)) or 0)
        items = list(
            db.scalars(
                select(Invitation)
                .where(*filters)
                .order_by(Invitation.created_at.desc(), Invitation.id.desc())
                .limit(limit)
                .offset(offset)
            ).all()
        )
        return items, total

    def list_pending_for_user(
        self,
        db: Session,
        *,
        user: User,
    ) -> list[dict[str, Any]]:
        """List active non-expired pending invitations addressed to the current user."""
        now = datetime.now(UTC)
        match_clauses = [
            Invitation.invited_github_user_id == user.github_user_id,
            func.lower(Invitation.invited_github_username) == user.username.strip().lower(),
        ]
        if user.email_verified and user.email:
            match_clauses.append(func.lower(Invitation.invited_email) == user.email.strip().lower())

        rows = db.execute(
            select(Invitation, Organization, Repository)
            .join(Organization, Organization.id == Invitation.organization_id)
            .join(Repository, Repository.id == Invitation.repository_id)
            .where(
                Invitation.status == "pending",
                Invitation.expires_at > now,
                Organization.status == "active",
                Repository.status == "active",
                or_(*match_clauses),
            )
            .order_by(Invitation.created_at.desc(), Invitation.id.desc())
        ).all()

        return [
            {
                "id": inv.id,
                "organization_id": org.id,
                "organization_name": org.name,
                "repository_id": repo.id,
                "repository_full_name": repo.full_name,
                "role": inv.role,
                "invited_github_username": inv.invited_github_username,
                "invited_email": inv.invited_email,
                "status": inv.status,
                "expires_at": inv.expires_at,
                "can_accept": True,
                "identity_match_reason": None,
            }
            for inv, org, repo in rows
        ]

    def preview_invitation(
        self,
        db: Session,
        *,
        raw_token: str,
        user: User,
    ) -> dict[str, Any]:
        """Validate token and return invitation metadata with recipient match check."""
        token_hash = hash_invitation_token(raw_token)
        row = db.execute(
            select(Invitation, Organization, Repository)
            .join(Organization, Organization.id == Invitation.organization_id)
            .join(Repository, Repository.id == Invitation.repository_id)
            .where(Invitation.token_hash == token_hash)
        ).first()
        if row is None:
            raise LookupError("Invitation not found.")

        inv, org, repo = row
        now = datetime.now(UTC)
        effective_status = inv.status
        if effective_status == "pending" and _ensure_utc(inv.expires_at) <= now:
            effective_status = "expired"

        matched, reason = self._verify_recipient_identity(inv, user)
        can_accept = (
            matched
            and effective_status == "pending"
            and org.status == "active"
            and repo.status == "active"
        )
        if effective_status != "pending":
            reason = f"Invitation is {effective_status}."
        elif org.status != "active":
            reason = "Organization is currently suspended."
        elif repo.status != "active":
            reason = f"Repository is currently {repo.status}."

        return {
            "id": inv.id,
            "organization_id": org.id,
            "organization_name": org.name,
            "repository_id": repo.id,
            "repository_full_name": repo.full_name,
            "role": inv.role,
            "invited_github_username": inv.invited_github_username,
            "invited_email": inv.invited_email,
            "status": effective_status,
            "expires_at": inv.expires_at,
            "can_accept": can_accept,
            "identity_match_reason": reason,
        }

    def accept_invitation(
        self,
        db: Session,
        *,
        user: User,
        raw_token: str | None = None,
        invitation_id: int | None = None,
    ) -> dict[str, Any]:
        """Atomically verify identity, consume single-use invitation, and grant memberships."""
        if not user.is_active:
            raise PermissionError("User account is deactivated.")

        try:
            stmt = select(Invitation)
            if raw_token is not None:
                stmt = stmt.where(Invitation.token_hash == hash_invitation_token(raw_token))
            elif invitation_id is not None:
                stmt = stmt.where(Invitation.id == invitation_id)
            else:
                raise ValueError("Invitation token or ID is required.")

            inv = db.scalar(stmt.with_for_update())
            if inv is None:
                raise LookupError("Invitation not found.")

            now = datetime.now(UTC)
            if inv.status != "pending":
                raise ValueError(f"Invitation has already been {inv.status}.")

            if _ensure_utc(inv.expires_at) <= now:
                inv.status = "expired"
                db.commit()
                raise ValueError("Invitation has expired.")

            matched, reason = self._verify_recipient_identity(inv, user)
            if not matched:
                raise PermissionError(reason or "Authenticated user does not match invitation recipient.")

            org = db.get(Organization, inv.organization_id)
            repo = db.get(Repository, inv.repository_id)
            if org is None or org.status == "deleted" or repo is None or repo.status == "disconnected":
                raise LookupError("Target organization or repository no longer exists.")
            if org.status != "active":
                raise PermissionError("Organization is currently suspended.")
            if repo.status != "active":
                raise PermissionError(f"Repository is currently {repo.status}.")

            org_member = db.scalar(
                select(OrganizationMember).where(
                    OrganizationMember.organization_id == org.id,
                    OrganizationMember.user_id == user.id,
                )
            )
            if org_member is None:
                org_member = OrganizationMember(
                    organization_id=org.id,
                    user_id=user.id,
                    role="member",
                    status="active",
                    joined_at=now,
                )
                db.add(org_member)
                db.flush()
            elif org_member.status != "active":
                raise PermissionError("Your membership in this organization is suspended.")

            repo_member = db.scalar(
                select(RepositoryMember).where(
                    RepositoryMember.repository_id == repo.id,
                    RepositoryMember.user_id == user.id,
                )
            )
            if repo_member is None:
                repo_member = RepositoryMember(
                    organization_id=org.id,
                    repository_id=repo.id,
                    user_id=user.id,
                    role=inv.role,
                    assigned_by_user_id=inv.invited_by_user_id,
                    created_at=now,
                    updated_at=now,
                )
                db.add(repo_member)
            elif repo_member.role != "owner":
                repo_member.role = inv.role
                repo_member.updated_at = now

            inv.status = "accepted"
            inv.accepted_by_user_id = user.id
            inv.accepted_at = now

            self._record_audit(
                db,
                actor_user_id=user.id,
                organization_id=org.id,
                repository_id=repo.id,
                action="invitation.accepted",
                target_id=str(inv.id),
                metadata={"role": inv.role},
            )
            db.commit()
            authorization_service.invalidate_repo_permission(
                repository_id=repo.id,
                user_id=user.id,
            )
            return {
                "accepted": True,
                "invitation_id": inv.id,
                "organization_id": org.id,
                "repository_id": repo.id,
                "role": repo_member.role,
                "accepted_at": now,
            }
        except Exception:
            db.rollback()
            raise

    def cancel_invitation(
        self,
        db: Session,
        *,
        repository_id: int,
        invitation_id: int,
        actor_user: User,
    ) -> Invitation:
        """Cancel a pending invitation (Repository Owner only)."""
        repo, org, _owner = repository_service.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user.id,
            allowed_roles=("owner",),
        )
        inv = db.scalar(
            select(Invitation).where(
                Invitation.id == invitation_id,
                Invitation.repository_id == repo.id,
            )
        )
        if inv is None:
            raise LookupError("Invitation not found.")
        if inv.status != "pending":
            raise ValueError(f"Cannot cancel an invitation with status '{inv.status}'.")

        try:
            inv.status = "cancelled"
            self._record_audit(
                db,
                actor_user_id=actor_user.id,
                organization_id=org.id,
                repository_id=repo.id,
                action="invitation.cancelled",
                target_id=str(inv.id),
                metadata={},
            )
            db.commit()
            db.refresh(inv)
            return inv
        except Exception:
            db.rollback()
            raise

    def resend_invitation(
        self,
        db: Session,
        *,
        repository_id: int,
        invitation_id: int,
        actor_user: User,
    ) -> tuple[Invitation, str, bool]:
        """Rotate token hash and extend expiration for a pending/expired invitation (Owner only)."""
        repo, org, _owner = repository_service.get_accessible_repository(
            db,
            repository_id=repository_id,
            user_id=actor_user.id,
            allowed_roles=("owner",),
            require_active_repo=True,
        )
        inv = db.scalar(
            select(Invitation).where(
                Invitation.id == invitation_id,
                Invitation.repository_id == repo.id,
            )
        )
        if inv is None:
            raise LookupError("Invitation not found.")
        if inv.status not in {"pending", "expired"}:
            raise ValueError(f"Cannot resend an invitation with status '{inv.status}'.")

        now = datetime.now(UTC)
        raw_token = secrets.token_urlsafe(32)
        inv.token_hash = hash_invitation_token(raw_token)
        inv.status = "pending"
        inv.expires_at = now + timedelta(days=max(1, int(settings.INVITATION_EXPIRE_DAYS)))

        try:
            self._record_audit(
                db,
                actor_user_id=actor_user.id,
                organization_id=org.id,
                repository_id=repo.id,
                action="invitation.resent",
                target_id=str(inv.id),
                metadata={"role": inv.role},
            )
            db.commit()
            db.refresh(inv)
        except Exception:
            db.rollback()
            raise

        invite_url = build_invitation_url(raw_token)
        email_dispatched = False
        if inv.invited_email:
            email_dispatched = email_service.send_invitation_email(
                to_email=inv.invited_email,
                organization_name=org.name,
                repository_full_name=repo.full_name,
                role=inv.role,
                inviter_username=actor_user.username,
                invitation_url=invite_url,
            )

        return inv, invite_url, email_dispatched


invitation_service = InvitationService()
