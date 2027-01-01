import re
from datetime import UTC, datetime
from typing import Any

from email_validator import EmailNotValidError, validate_email
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    AdminVerificationRequest,
    Organization,
    OrganizationMember,
    PasskeyCredential,
    User,
)
from app.services.admin_verification_service import (
    VerificationConflictError,
    VerificationError,
    admin_verification_service,
)
from app.services.audit_service import audit_service
from app.services.auth_service import auth_service
from app.services.passkey_service import (
    PasskeyCloneDetectedError,
    PasskeyVerificationError,
    passkey_service,
)


def _normalize_email(email: str) -> str:
    try:
        return validate_email((email or "").strip(), check_deliverability=False).normalized.lower()
    except EmailNotValidError as exc:
        raise VerificationError("A valid email address is required.") from exc


def _derive_username(email: str, explicit: str | None = None) -> str:
    raw = (explicit or email.split("@", 1)[0]).strip().lower()
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-._")[:80]
    return cleaned or "admin"


class AdminAuthService:
    """High-level orchestration for passwordless Admin enrollment, login, recovery, and passkey management."""

    @staticmethod
    def active_passkey_count(db: Session, user_id: int) -> int:
        return int(
            db.scalar(
                select(func.count(PasskeyCredential.id)).where(
                    PasskeyCredential.user_id == user_id,
                    PasskeyCredential.revoked_at.is_(None),
                )
            )
            or 0
        )

    @staticmethod
    def get_admin_org_ids(db: Session, user_id: int) -> list[int]:
        return [
            int(oid)
            for oid in db.scalars(
                select(OrganizationMember.organization_id).where(
                    OrganizationMember.user_id == user_id,
                    OrganizationMember.role == "org_admin",
                    OrganizationMember.status == "active",
                )
            ).all()
        ]

    def create_super_admin_bootstrap(
        self,
        db: Session,
        *,
        email: str,
        username: str | None = None,
        request_ip: str | None = None,
        dispatch_mode: str = "celery",
    ) -> tuple[User, AdminVerificationRequest, str]:
        """CLI bootstrap: create pending Super Admin and send approval ONLY to ADMIN_VERIFICATION_EMAIL_ID."""
        admin_verification_service.ensure_centralized_email_configured()
        norm_email = _normalize_email(email)

        existing = db.scalar(
            select(User).where(
                func.lower(User.email) == norm_email,
                User.auth_policy == "passkey_only",
            )
        )
        if existing is not None:
            if existing.account_status == "active" and existing.is_active:
                raise VerificationConflictError(
                    f"An active passkey Admin account already exists for {norm_email}."
                )
            target_user = existing
        else:
            target_user = User(
                github_user_id=None,
                username=_derive_username(norm_email, username),
                email=norm_email,
                email_verified=False,
                role="admin",
                platform_role="super_admin",
                account_status="pending_enrollment",
                auth_policy="passkey_only",
                is_active=False,
            )
            db.add(target_user)
            db.flush()

        req, raw_enroll_secret = admin_verification_service.create_request(
            db,
            target_user=target_user,
            request_type="CREATE_SUPER_ADMIN",
            requested_role="super_admin",
            requested_by_user_id=None,
            organization_id=None,
            request_ip=request_ip,
            dispatch_mode=dispatch_mode,
        )
        return target_user, req, raw_enroll_secret

    def create_org_admin_request(
        self,
        db: Session,
        *,
        actor_super_admin: User,
        organization_id: int,
        email: str,
        username: str | None = None,
        request_ip: str | None = None,
        dispatch_mode: str = "celery",
    ) -> tuple[User, AdminVerificationRequest, str]:
        """Super Admin flow: create pending Organization Admin and request centralized approval."""
        admin_verification_service.ensure_centralized_email_configured()
        org = db.get(Organization, organization_id)
        if org is None or org.status == "deleted":
            raise LookupError("Organization not found.")
        if org.status != "active":
            raise VerificationConflictError("Cannot create an Organization Admin for an inactive organization.")

        norm_email = _normalize_email(email)
        existing = db.scalar(
            select(User).where(
                func.lower(User.email) == norm_email,
                User.auth_policy == "passkey_only",
            )
        )
        if existing is not None:
            if existing.platform_role == "super_admin":
                raise VerificationConflictError("Target email already belongs to a Super Admin account.")
            target_user = existing
        else:
            target_user = User(
                github_user_id=None,
                username=_derive_username(norm_email, username),
                email=norm_email,
                email_verified=False,
                role="developer",
                platform_role="user",
                account_status="pending_enrollment",
                auth_policy="passkey_only",
                is_active=False,
            )
            db.add(target_user)
            db.flush()

        # Pre-create suspended org membership; activated atomically ONLY after approval + passkey verify.
        membership = db.scalar(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == org.id,
                OrganizationMember.user_id == target_user.id,
            )
        )
        if membership is None:
            db.add(
                OrganizationMember(
                    organization_id=org.id,
                    user_id=target_user.id,
                    role="org_admin",
                    status="suspended",
                )
            )
            db.flush()
        elif membership.role == "org_admin" and membership.status == "active" and target_user.is_active:
            raise VerificationConflictError("User is already an active Organization Admin in this organization.")

        req, raw_handoff_code = admin_verification_service.create_request(
            db,
            target_user=target_user,
            request_type="CREATE_ORGANIZATION_ADMIN",
            requested_role="org_admin",
            requested_by_user_id=actor_super_admin.id,
            organization_id=org.id,
            request_ip=request_ip,
            dispatch_mode=dispatch_mode,
        )
        audit_service.record_audit_event(
            db,
            actor_user_id=actor_super_admin.id,
            organization_id=org.id,
            repository_id=None,
            action="admin.org_admin.creation_requested",
            target_type="user",
            target_id=str(target_user.id),
            metadata={"email": norm_email, "request_id": req.id},
            ip_address=request_ip,
            status="success",
        )
        db.commit()
        return target_user, req, raw_handoff_code

    def request_passkey_enrollment(
        self,
        db: Session,
        *,
        admin_user: User,
        jti: str | None,
        credential_name: str,
        request_type: str = "REGISTER_PASSKEY",
        replace_credential_id: str | None = None,
        request_ip: str | None = None,
        dispatch_mode: str = "celery",
    ) -> tuple[AdminVerificationRequest, str]:
        """Request adding or replacing a passkey for an existing Admin (requires fresh step-up)."""
        if request_type not in {"REGISTER_PASSKEY", "REPLACE_PASSKEY"}:
            raise VerificationError("request_type must be REGISTER_PASSKEY or REPLACE_PASSKEY.")
        if not passkey_service.is_step_up_valid(user_id=admin_user.id, jti=jti):
            raise PermissionError("Fresh passkey verification is required before enrolling a new passkey.")

        active_count = self.active_passkey_count(db, admin_user.id)
        max_keys = max(1, int(settings.ADMIN_MAX_PASSKEYS_PER_USER))
        if request_type == "REGISTER_PASSKEY" and active_count >= max_keys:
            raise VerificationConflictError(
                f"Maximum number of active passkeys ({max_keys}) reached."
            )

        clean_replace: str | None = None
        if request_type == "REPLACE_PASSKEY":
            clean_replace = (replace_credential_id or "").strip()
            if not clean_replace:
                raise VerificationError("replace_credential_id is required for REPLACE_PASSKEY.")
            cred = db.scalar(
                select(PasskeyCredential).where(
                    PasskeyCredential.credential_id == clean_replace,
                    PasskeyCredential.user_id == admin_user.id,
                    PasskeyCredential.revoked_at.is_(None),
                )
            )
            if cred is None:
                raise LookupError("Passkey credential to replace was not found.")

        req, _raw_secret = admin_verification_service.create_request(
            db,
            target_user=admin_user,
            request_type=request_type,
            requested_role=admin_user.platform_role if admin_user.platform_role == "super_admin" else "org_admin",
            requested_by_user_id=admin_user.id,
            organization_id=None,
            credential_name=credential_name,
            replace_credential_id=clean_replace,
            request_ip=request_ip,
            dispatch_mode=dispatch_mode,
        )
        cookie_val = admin_verification_service.create_enrollment_cookie_value(
            request_id=req.id,
            binding_hash=req.enrollment_session_binding,
        )
        return req, cookie_val

    def start_passkey_registration(
        self,
        db: Session,
        *,
        request_id: str,
        enroll_cookie: str | None,
    ) -> tuple[str, dict[str, Any]]:
        """Transition APPROVED -> ENROLLMENT_IN_PROGRESS and generate WebAuthn creation options."""
        req = admin_verification_service.mark_enrollment_in_progress(
            db,
            request_id=request_id,
            cookie_val=enroll_cookie,
        )
        target_user = db.get(User, req.target_user_id)
        if target_user is None:
            raise LookupError("Target Admin account not found.")
        return passkey_service.generate_registration_options_for_user(
            db,
            user=target_user,
            request_id=req.id,
        )

    def complete_passkey_registration(
        self,
        db: Session,
        *,
        request_id: str,
        enroll_cookie: str | None,
        challenge_id: str,
        credential: dict[str, Any],
        credential_name: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[PasskeyCredential, bool]:
        """Verify WebAuthn attestation, persist credential, activate account, and consume request atomically."""
        req = admin_verification_service.assert_enrollment_cookie_matches(
            db,
            request_id=request_id,
            cookie_val=enroll_cookie,
            for_update=True,
        )
        if req.status != "ENROLLMENT_IN_PROGRESS":
            raise VerificationConflictError(
                f"Enrollment is not in progress (current status: {req.status})."
            )
        target_user = db.get(User, req.target_user_id)
        if target_user is None:
            raise LookupError("Target Admin account not found.")

        verified = passkey_service.verify_registration(
            user=target_user,
            request_id=req.id,
            challenge_id=challenge_id,
            credential=credential,
        )

        label = (credential_name or req.credential_name or "Admin Passkey").strip()[:120]
        now = datetime.now(UTC)
        account_activated = False
        migrated_from_oauth = False

        try:
            # Atomic consumption guard.
            res = db.execute(
                update(AdminVerificationRequest)
                .where(
                    AdminVerificationRequest.id == req.id,
                    AdminVerificationRequest.status == "ENROLLMENT_IN_PROGRESS",
                )
                .values(status="CONSUMED", consumed_at=now)
            )
            if res.rowcount != 1:
                db.rollback()
                raise VerificationConflictError("Verification request has already been consumed.")

            new_cred = PasskeyCredential(
                user_id=target_user.id,
                credential_id=verified.credential_id,
                public_key=verified.public_key,
                sign_count=verified.sign_count,
                credential_name=label,
                transports=verified.transports,
                aaguid=verified.aaguid,
                backup_eligible=verified.backup_eligible,
                backup_state=verified.backup_state,
                device_type=verified.device_type,
                created_at=now,
            )
            db.add(new_cred)
            db.flush()

            if req.request_type == "REPLACE_PASSKEY" and req.replace_credential_id:
                old_cred = db.scalar(
                    select(PasskeyCredential).where(
                        PasskeyCredential.credential_id == req.replace_credential_id,
                        PasskeyCredential.user_id == target_user.id,
                        PasskeyCredential.revoked_at.is_(None),
                    )
                )
                if old_cred is not None:
                    old_cred.revoked_at = now
                    old_cred.revoked_by_user_id = target_user.id
                    old_cred.revocation_reason = f"Replaced via request {req.id}"

            if req.request_type in {
                "CREATE_SUPER_ADMIN",
                "CREATE_ORGANIZATION_ADMIN",
                "ACCOUNT_RECOVERY",
            }:
                target_user.is_active = True
                target_user.account_status = "active"
                target_user.email_verified = True
                account_activated = True

            if target_user.auth_policy != "passkey_only":
                target_user.auth_policy = "passkey_only"
                migrated_from_oauth = True

            if req.request_type == "CREATE_ORGANIZATION_ADMIN" and req.organization_id is not None:
                membership = db.scalar(
                    select(OrganizationMember).where(
                        OrganizationMember.organization_id == req.organization_id,
                        OrganizationMember.user_id == target_user.id,
                    )
                )
                if membership is None:
                    db.add(
                        OrganizationMember(
                            organization_id=req.organization_id,
                            user_id=target_user.id,
                            role="org_admin",
                            status="active",
                            joined_at=now,
                        )
                    )
                else:
                    membership.role = "org_admin"
                    membership.status = "active"

            audit_service.record_audit_event(
                db,
                actor_user_id=target_user.id,
                organization_id=req.organization_id,
                repository_id=None,
                action="admin.passkey.registered",
                target_type="passkey_credential",
                target_id=str(new_cred.id),
                metadata={
                    "request_id": req.id,
                    "request_type": req.request_type,
                    "credential_name": label,
                    "device_type": verified.device_type,
                    "backup_state": verified.backup_state,
                },
                ip_address=ip_address,
                user_agent=user_agent,
                status="success",
            )
            if account_activated:
                audit_service.record_audit_event(
                    db,
                    actor_user_id=target_user.id,
                    organization_id=req.organization_id,
                    repository_id=None,
                    action="admin.account.activated",
                    target_type="user",
                    target_id=str(target_user.id),
                    metadata={"request_id": req.id, "request_type": req.request_type},
                    ip_address=ip_address,
                    user_agent=user_agent,
                    status="success",
                )
            db.commit()
            db.refresh(new_cred)
        except IntegrityError as exc:
            db.rollback()
            raise VerificationConflictError("This passkey credential is already registered.") from exc
        except Exception:
            db.rollback()
            raise

        if migrated_from_oauth:
            auth_service.revoke_all_user_sessions(db=db, user_id=target_user.id)

        return new_cred, account_activated

    def authenticate_with_passkey(
        self,
        db: Session,
        *,
        challenge_id: str,
        credential: dict[str, Any],
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[User, str, str]:
        """Verify WebAuthn login assertion and create a passkey-bound AuthSession."""
        cred_id = str(credential.get("id") or credential.get("rawId") or "").strip()
        if not cred_id:
            raise PasskeyVerificationError("Missing credential identifier.")

        cred = db.scalar(
            select(PasskeyCredential).where(
                PasskeyCredential.credential_id == cred_id,
                PasskeyCredential.revoked_at.is_(None),
            )
        )
        if cred is None:
            audit_service.record_audit_event(
                db,
                actor_user_id=None,
                organization_id=None,
                repository_id=None,
                action="admin.auth.login_failed",
                target_type="passkey_credential",
                target_id="unknown",
                metadata={"reason": "unknown_or_revoked_credential"},
                ip_address=ip_address,
                user_agent=user_agent,
                status="failure",
            )
            db.commit()
            raise PasskeyVerificationError("Invalid or revoked passkey credential.")

        user = db.get(User, cred.user_id)
        if user is None or not user.is_active or user.account_status != "active":
            audit_service.record_audit_event(
                db,
                actor_user_id=cred.user_id,
                organization_id=None,
                repository_id=None,
                action="admin.auth.login_failed",
                target_type="user",
                target_id=str(cred.user_id),
                metadata={"reason": "account_inactive_or_pending"},
                ip_address=ip_address,
                user_agent=user_agent,
                status="failure",
            )
            db.commit()
            raise PermissionError("Administrative account is inactive or pending enrollment.")

        if not auth_service.is_admin_account(db, user):
            raise PermissionError("Account does not hold administrative privileges.")

        try:
            new_count, backed_up = passkey_service.verify_authentication(
                purpose="login",
                challenge_id=challenge_id,
                credential=credential,
                stored_credential=cred,
            )
        except PasskeyCloneDetectedError as exc:
            audit_service.record_audit_event(
                db,
                actor_user_id=user.id,
                organization_id=None,
                repository_id=None,
                action="admin.auth.clone_detected",
                target_type="passkey_credential",
                target_id=str(cred.id),
                metadata={"reason": str(exc)},
                ip_address=ip_address,
                user_agent=user_agent,
                status="failure",
            )
            db.commit()
            raise
        except PasskeyVerificationError as exc:
            audit_service.record_audit_event(
                db,
                actor_user_id=user.id,
                organization_id=None,
                repository_id=None,
                action="admin.auth.login_failed",
                target_type="passkey_credential",
                target_id=str(cred.id),
                metadata={"reason": str(exc)},
                ip_address=ip_address,
                user_agent=user_agent,
                status="failure",
            )
            db.commit()
            raise

        now = datetime.now(UTC)
        cred.sign_count = new_count
        cred.backup_state = backed_up
        cred.last_used_at = now
        user.last_login_at = now
        audit_service.record_audit_event(
            db,
            actor_user_id=user.id,
            organization_id=None,
            repository_id=None,
            action="admin.auth.login_succeeded",
            target_type="user",
            target_id=str(user.id),
            metadata={"credential_id": cred.id, "credential_name": cred.credential_name},
            ip_address=ip_address,
            user_agent=user_agent,
            status="success",
        )
        db.commit()

        access_token, refresh_token = auth_service.create_session_tokens(
            db=db,
            user=user,
            user_agent=user_agent,
            ip_address=ip_address,
            auth_method="passkey",
            user_verified=True,
            authenticated_at=now,
        )
        return user, access_token, refresh_token

    def verify_step_up(
        self,
        db: Session,
        *,
        user: User,
        jti: str | None,
        challenge_id: str,
        credential: dict[str, Any],
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> int:
        """Verify fresh passkey assertion for an already logged-in Admin."""
        if not jti:
            raise PermissionError("Active session token identifier is required.")
        cred_id = str(credential.get("id") or credential.get("rawId") or "").strip()
        cred = db.scalar(
            select(PasskeyCredential).where(
                PasskeyCredential.credential_id == cred_id,
                PasskeyCredential.user_id == user.id,
                PasskeyCredential.revoked_at.is_(None),
            )
        )
        if cred is None:
            raise PasskeyVerificationError("Invalid or revoked passkey credential.")

        new_count, backed_up = passkey_service.verify_authentication(
            purpose="step_up",
            challenge_id=challenge_id,
            credential=credential,
            stored_credential=cred,
            expected_user_id=user.id,
        )
        cred.sign_count = new_count
        cred.backup_state = backed_up
        cred.last_used_at = datetime.now(UTC)
        ttl = passkey_service.record_step_up(user_id=user.id, jti=jti)
        audit_service.record_audit_event(
            db,
            actor_user_id=user.id,
            organization_id=None,
            repository_id=None,
            action="admin.auth.step_up_succeeded",
            target_type="passkey_credential",
            target_id=str(cred.id),
            metadata={},
            ip_address=ip_address,
            user_agent=user_agent,
            status="success",
        )
        db.commit()
        return ttl

    def revoke_passkey(
        self,
        db: Session,
        *,
        admin_user: User,
        jti: str | None,
        credential_id: str,
        reason: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> PasskeyCredential:
        """Revoke an owned passkey (requires fresh step-up and preserves at least 1 active key)."""
        if not passkey_service.is_step_up_valid(user_id=admin_user.id, jti=jti):
            raise PermissionError("Fresh passkey verification is required to revoke a passkey.")

        cred = db.scalar(
            select(PasskeyCredential)
            .where(
                PasskeyCredential.credential_id == credential_id,
                PasskeyCredential.user_id == admin_user.id,
                PasskeyCredential.revoked_at.is_(None),
            )
            .with_for_update()
        )
        if cred is None:
            raise LookupError("Active passkey credential not found.")

        if self.active_passkey_count(db, admin_user.id) <= 1:
            raise VerificationConflictError(
                "Cannot revoke your last active passkey. Register a backup passkey first."
            )

        now = datetime.now(UTC)
        cred.revoked_at = now
        cred.revoked_by_user_id = admin_user.id
        cred.revocation_reason = (reason or "User revoked").strip()[:255]
        audit_service.record_audit_event(
            db,
            actor_user_id=admin_user.id,
            organization_id=None,
            repository_id=None,
            action="admin.passkey.revoked",
            target_type="passkey_credential",
            target_id=str(cred.id),
            metadata={"credential_name": cred.credential_name, "reason": cred.revocation_reason},
            ip_address=ip_address,
            user_agent=user_agent,
            status="warning",
        )
        db.commit()
        db.refresh(cred)
        return cred

    def initiate_recovery_cli(
        self,
        db: Session,
        *,
        email: str,
        revoke_all_keys: bool = True,
        dispatch_mode: str = "celery",
    ) -> tuple[User, AdminVerificationRequest, str]:
        """Operator-assisted recovery: revoke sessions/keys, request approval, return recovery secret once."""
        admin_verification_service.ensure_centralized_email_configured()
        norm_email = _normalize_email(email)
        user = db.scalar(
            select(User).where(
                func.lower(User.email) == norm_email,
                User.auth_policy == "passkey_only",
            )
        )
        if user is None:
            raise LookupError(f"No passkey Admin account found for {norm_email}.")

        now = datetime.now(UTC)
        auth_service.revoke_all_user_sessions(db=db, user_id=user.id)
        if revoke_all_keys:
            db.execute(
                update(PasskeyCredential)
                .where(
                    PasskeyCredential.user_id == user.id,
                    PasskeyCredential.revoked_at.is_(None),
                )
                .values(
                    revoked_at=now,
                    revocation_reason="Revoked during operator-assisted account recovery",
                )
            )
        user.account_status = "recovery_required"
        audit_service.record_audit_event(
            db,
            actor_user_id=None,
            organization_id=None,
            repository_id=None,
            action="admin.recovery.operator_initiated",
            target_type="user",
            target_id=str(user.id),
            metadata={"revoke_all_keys": revoke_all_keys},
            status="warning",
        )
        db.commit()

        req, recovery_secret = admin_verification_service.create_request(
            db,
            target_user=user,
            request_type="ACCOUNT_RECOVERY",
            requested_role=user.platform_role if user.platform_role == "super_admin" else "org_admin",
            requested_by_user_id=None,
            organization_id=None,
            request_ip="cli",
            dispatch_mode=dispatch_mode,
        )
        return user, req, recovery_secret

    def enroll_existing_admins_cli(
        self,
        db: Session,
        *,
        dispatch_mode: str = "celery",
    ) -> list[tuple[User, AdminVerificationRequest, str]]:
        """Migration helper: create passkey enrollment requests for active admins still on github_oauth."""
        admin_verification_service.ensure_centralized_email_configured()
        org_admin_user_ids = set(
            db.scalars(
                select(OrganizationMember.user_id).where(
                    OrganizationMember.role == "org_admin",
                    OrganizationMember.status == "active",
                )
            ).all()
        )
        candidates = list(
            db.scalars(
                select(User).where(
                    User.auth_policy == "github_oauth",
                    User.is_active.is_(True),
                    User.email.is_not(None),
                )
            ).all()
        )
        results: list[tuple[User, AdminVerificationRequest, str]] = []
        for user in candidates:
            is_target = (
                user.platform_role == "super_admin"
                or user.role == "admin"
                or user.id in org_admin_user_ids
            )
            if not is_target:
                continue
            role_label = "super_admin" if user.platform_role == "super_admin" else "org_admin"
            req, secret = admin_verification_service.create_request(
                db,
                target_user=user,
                request_type="REGISTER_PASSKEY",
                requested_role=role_label,
                requested_by_user_id=None,
                organization_id=None,
                request_ip="cli-migration",
                dispatch_mode=dispatch_mode,
            )
            results.append((user, req, secret))
        return results


admin_auth_service = AdminAuthService()
