import base64
import hashlib
import hmac
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    ACTIVE_VERIFICATION_STATUSES,
    VALID_ADMIN_VERIFICATION_TYPES,
    AdminVerificationRequest,
    Organization,
    User,
)
from app.services.audit_service import audit_service

logger = logging.getLogger(__name__)

_ENROLL_COOKIE_TTL_SECONDS = 1800


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def hash_secret(raw: str) -> str:
    """Compute SHA-256 hex digest of a cryptographic secret or token."""
    return hashlib.sha256(raw.strip().encode("utf-8")).hexdigest()


class VerificationError(ValueError):
    """Generic validation/state error for Admin verification workflows."""


class VerificationNotFoundError(LookupError):
    """Raised when an Admin verification request or token does not exist."""


class VerificationExpiredError(ValueError):
    """Raised when a verification token or request has expired or been closed."""


class VerificationConflictError(ValueError):
    """Raised on concurrent or invalid state transitions."""


class VerificationBindingError(PermissionError):
    """Raised when an enrollment session cookie or secret does not match the request."""


class AdminVerificationService:
    """Lifecycle manager for centralized email-approved Admin verification requests."""

    @staticmethod
    def ensure_centralized_email_configured() -> str:
        """Fail securely if ADMIN_VERIFICATION_EMAIL_ID is missing or malformed."""
        return settings.effective_admin_verification_email

    def create_request(
        self,
        db: Session,
        *,
        target_user: User,
        request_type: str,
        requested_role: str,
        requested_by_user_id: int | None = None,
        organization_id: int | None = None,
        credential_name: str | None = None,
        replace_credential_id: str | None = None,
        request_ip: str | None = None,
        enrollment_secret: str | None = None,
        dispatch_mode: str = "celery",
    ) -> tuple[AdminVerificationRequest, str]:
        """Create a PENDING verification request and dispatch approval ONLY to ADMIN_VERIFICATION_EMAIL_ID.

        Returns ``(request_row, raw_enrollment_secret)``.
        The raw approval token is never returned or persisted in plaintext.
        """
        # Strictly validate centralized mailbox BEFORE modifying database state.
        self.ensure_centralized_email_configured()

        if request_type not in VALID_ADMIN_VERIFICATION_TYPES:
            raise VerificationError(f"Unsupported verification request type: {request_type}")
        if request_type == "CREATE_ORGANIZATION_ADMIN" and organization_id is None:
            raise VerificationError("organization_id is required for CREATE_ORGANIZATION_ADMIN.")

        now = datetime.now(UTC)
        expiry_minutes = max(1, int(settings.ADMIN_VERIFICATION_TOKEN_EXPIRY_MINUTES))
        expires_at = now + timedelta(minutes=expiry_minutes)

        # Revoke any stale active request of the same type for this user to avoid deadlocks/floods.
        stale = list(
            db.scalars(
                select(AdminVerificationRequest).where(
                    AdminVerificationRequest.target_user_id == target_user.id,
                    AdminVerificationRequest.request_type == request_type,
                    AdminVerificationRequest.status.in_(ACTIVE_VERIFICATION_STATUSES),
                )
            ).all()
        )
        for old_req in stale:
            if _ensure_utc(old_req.expires_at) <= now:
                old_req.status = "EXPIRED"
            else:
                old_req.status = "REVOKED"
                old_req.revoked_at = now

        db.flush()

        raw_approval_token = secrets.token_urlsafe(32)
        raw_enroll_secret = enrollment_secret or secrets.token_urlsafe(32)

        req = AdminVerificationRequest(
            id=str(uuid4()),
            target_user_id=target_user.id,
            requested_by_user_id=requested_by_user_id,
            organization_id=organization_id,
            request_type=request_type,
            requested_role=requested_role,
            token_hash=hash_secret(raw_approval_token),
            enrollment_session_binding=hash_secret(raw_enroll_secret),
            replace_credential_id=replace_credential_id,
            credential_name=(credential_name or "").strip()[:120] or None,
            status="PENDING",
            email_delivery_status="queued",
            expires_at=expires_at,
            created_at=now,
            request_ip=(request_ip or "")[:64] or None,
        )
        db.add(req)
        db.flush()

        audit_service.record_audit_event(
            db,
            actor_user_id=requested_by_user_id,
            organization_id=organization_id,
            repository_id=None,
            action="admin.verification.requested",
            target_type="admin_verification_request",
            target_id=req.id,
            metadata={
                "request_type": request_type,
                "target_user_id": target_user.id,
                "target_email": target_user.email,
                "requested_role": requested_role,
                "expires_at": expires_at.isoformat(),
            },
            ip_address=request_ip,
            status="success",
        )
        db.commit()
        db.refresh(req)

        self._dispatch_approval_email(
            db,
            req=req,
            target_user=target_user,
            raw_approval_token=raw_approval_token,
            dispatch_mode=dispatch_mode,
        )
        db.refresh(req)
        return req, raw_enroll_secret

    def _dispatch_approval_email(
        self,
        db: Session,
        *,
        req: AdminVerificationRequest,
        target_user: User,
        raw_approval_token: str,
        dispatch_mode: str,
    ) -> None:
        from app.services.email_service import email_service
        from app.tasks.email_tasks import (
            build_admin_approval_url,
            encrypt_approval_token_for_queue,
            send_admin_verification_email_task,
        )

        if dispatch_mode == "sync":
            org_name = None
            if req.organization_id is not None:
                org = db.get(Organization, req.organization_id)
                org_name = org.name if org else None
            approval_url = build_admin_approval_url(raw_approval_token)
            req.email_attempts = int(req.email_attempts or 0) + 1
            try:
                email_service.send_admin_verification_email(
                    request_id=req.id,
                    operation_type=req.request_type,
                    target_email=target_user.email or target_user.username,
                    requested_role=req.requested_role,
                    organization_name=org_name,
                    requested_at=req.created_at,
                    expires_at=req.expires_at,
                    approval_url=approval_url,
                )
            except Exception as exc:
                req.email_delivery_status = "failed"
                audit_service.record_audit_event(
                    db,
                    actor_user_id=None,
                    organization_id=req.organization_id,
                    repository_id=None,
                    action="admin.verification.email_failed",
                    target_type="admin_verification_request",
                    target_id=req.id,
                    metadata={"request_type": req.request_type, "error": str(exc)[:200]},
                    status="failure",
                )
                db.commit()
                raise RuntimeError(
                    "Failed to deliver admin verification email to ADMIN_VERIFICATION_EMAIL_ID."
                ) from exc

            req.email_delivery_status = "sent"
            req.email_sent_at = datetime.now(UTC)
            audit_service.record_audit_event(
                db,
                actor_user_id=None,
                organization_id=req.organization_id,
                repository_id=None,
                action="admin.verification.email_sent",
                target_type="admin_verification_request",
                target_id=req.id,
                metadata={"request_type": req.request_type, "delivery": "sync"},
                status="success",
            )
            db.commit()
            return

        # Default: Celery async dispatch with Fernet-encrypted token payload.
        encrypted = encrypt_approval_token_for_queue(raw_approval_token)
        try:
            send_admin_verification_email_task.delay(req.id, encrypted)
        except Exception as exc:
            logger.error("Failed to enqueue admin verification email for %s: %s", req.id, exc)
            req.email_delivery_status = "failed"
            audit_service.record_audit_event(
                db,
                actor_user_id=None,
                organization_id=req.organization_id,
                repository_id=None,
                action="admin.verification.email_failed",
                target_type="admin_verification_request",
                target_id=req.id,
                metadata={"request_type": req.request_type, "error": "queue_dispatch_failed"},
                status="failure",
            )
            db.commit()
            raise RuntimeError(
                "Could not queue admin verification email delivery."
            ) from exc

    def _serialize_preview(
        self,
        db: Session,
        req: AdminVerificationRequest,
    ) -> dict[str, Any]:
        target = db.get(User, req.target_user_id)
        org_name = None
        if req.organization_id is not None:
            org = db.get(Organization, req.organization_id)
            org_name = org.name if org else None

        now = datetime.now(UTC)
        effective_status = req.status
        if effective_status in ACTIVE_VERIFICATION_STATUSES and _ensure_utc(req.expires_at) <= now:
            effective_status = "EXPIRED"

        return {
            "request_id": req.id,
            "request_type": req.request_type,
            "target_email": target.email if target else None,
            "target_username": target.username if target else None,
            "requested_role": req.requested_role,
            "organization_id": req.organization_id,
            "organization_name": org_name,
            "status": effective_status,
            "email_delivery_status": req.email_delivery_status,
            "created_at": req.created_at,
            "expires_at": req.expires_at,
            "approved_at": req.approved_at,
            "rejected_at": req.rejected_at,
            "consumed_at": req.consumed_at,
        }

    def preview_by_token(self, db: Session, *, raw_token: str) -> dict[str, Any]:
        """Strictly read-only preview of a verification request by raw approval token."""
        if not raw_token or not raw_token.strip():
            raise VerificationNotFoundError("Verification token is required.")
        token_h = hash_secret(raw_token)
        req = db.scalar(
            select(AdminVerificationRequest).where(
                AdminVerificationRequest.token_hash == token_h
            )
        )
        if req is None:
            raise VerificationNotFoundError("Verification request not found.")
        return self._serialize_preview(db, req)

    def approve_by_token(
        self,
        db: Session,
        *,
        raw_token: str,
        confirm: bool,
        approver_ip: str | None = None,
        approver_user_id: int | None = None,
        decision_note: str | None = None,
        user_agent: str | None = None,
    ) -> AdminVerificationRequest:
        """Atomically transition a PENDING request to APPROVED after explicit confirmation."""
        if not confirm:
            raise VerificationError("Explicit confirmation (confirm=true) is required to approve.")
        token_h = hash_secret(raw_token)
        now = datetime.now(UTC)

        req = db.scalar(
            select(AdminVerificationRequest)
            .where(AdminVerificationRequest.token_hash == token_h)
            .with_for_update()
        )
        if req is None:
            raise VerificationNotFoundError("Verification request not found.")

        if req.status != "PENDING":
            raise VerificationConflictError(f"Request cannot be approved from status '{req.status}'.")
        if _ensure_utc(req.expires_at) <= now:
            req.status = "EXPIRED"
            db.commit()
            raise VerificationExpiredError("Verification request has expired.")

        res = db.execute(
            update(AdminVerificationRequest)
            .where(
                AdminVerificationRequest.id == req.id,
                AdminVerificationRequest.status == "PENDING",
            )
            .values(
                status="APPROVED",
                approved_at=now,
                approver_ip=(approver_ip or "")[:64] or None,
                approver_user_id=approver_user_id,
                decision_note=(decision_note or "").strip()[:500] or None,
            )
        )
        if res.rowcount != 1:
            db.rollback()
            raise VerificationConflictError("Verification request was concurrently modified.")

        audit_service.record_audit_event(
            db,
            actor_user_id=approver_user_id,
            organization_id=req.organization_id,
            repository_id=None,
            action="admin.verification.approved",
            target_type="admin_verification_request",
            target_id=req.id,
            metadata={"request_type": req.request_type, "target_user_id": req.target_user_id},
            ip_address=approver_ip,
            user_agent=user_agent,
            status="success",
        )
        db.commit()
        db.refresh(req)
        return req

    def reject_by_token(
        self,
        db: Session,
        *,
        raw_token: str,
        confirm: bool,
        approver_ip: str | None = None,
        approver_user_id: int | None = None,
        decision_note: str | None = None,
        user_agent: str | None = None,
    ) -> AdminVerificationRequest:
        """Atomically transition a PENDING request to REJECTED after explicit confirmation."""
        if not confirm:
            raise VerificationError("Explicit confirmation (confirm=true) is required to reject.")
        token_h = hash_secret(raw_token)
        now = datetime.now(UTC)

        req = db.scalar(
            select(AdminVerificationRequest)
            .where(AdminVerificationRequest.token_hash == token_h)
            .with_for_update()
        )
        if req is None:
            raise VerificationNotFoundError("Verification request not found.")

        if req.status != "PENDING":
            raise VerificationConflictError(f"Request cannot be rejected from status '{req.status}'.")
        if _ensure_utc(req.expires_at) <= now:
            req.status = "EXPIRED"
            db.commit()
            raise VerificationExpiredError("Verification request has expired.")

        res = db.execute(
            update(AdminVerificationRequest)
            .where(
                AdminVerificationRequest.id == req.id,
                AdminVerificationRequest.status == "PENDING",
            )
            .values(
                status="REJECTED",
                rejected_at=now,
                approver_ip=(approver_ip or "")[:64] or None,
                approver_user_id=approver_user_id,
                decision_note=(decision_note or "").strip()[:500] or None,
            )
        )
        if res.rowcount != 1:
            db.rollback()
            raise VerificationConflictError("Verification request was concurrently modified.")

        audit_service.record_audit_event(
            db,
            actor_user_id=approver_user_id,
            organization_id=req.organization_id,
            repository_id=None,
            action="admin.verification.rejected",
            target_type="admin_verification_request",
            target_id=req.id,
            metadata={"request_type": req.request_type, "target_user_id": req.target_user_id},
            ip_address=approver_ip,
            user_agent=user_agent,
            status="warning",
        )
        db.commit()
        db.refresh(req)
        return req

    @staticmethod
    def create_enrollment_cookie_value(
        *,
        request_id: str,
        binding_hash: str,
    ) -> str:
        """Create an HMAC-signed enrollment session cookie bound to request_id and binding hash."""
        exp = int((datetime.now(UTC) + timedelta(seconds=_ENROLL_COOKIE_TTL_SECONDS)).timestamp())
        payload = {
            "rid": request_id,
            "bh": binding_hash,
            "nonce": secrets.token_urlsafe(12),
            "exp": exp,
        }
        payload_b64 = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        ).decode("ascii").rstrip("=")
        sig = hmac.new(
            settings.effective_jwt_secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        return f"{payload_b64}.{sig}"

    @staticmethod
    def parse_enrollment_cookie_value(cookie_val: str | None) -> tuple[str, str]:
        """Verify HMAC signature and expiry of enrollment cookie, returning (request_id, binding_hash)."""
        if not cookie_val or "." not in cookie_val:
            raise VerificationBindingError("Valid enrollment session cookie is required.")
        payload_b64, sig = cookie_val.rsplit(".", 1)
        expected_sig = hmac.new(
            settings.effective_jwt_secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            raise VerificationBindingError("Invalid enrollment session signature.")

        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        try:
            payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception as exc:
            raise VerificationBindingError("Malformed enrollment session cookie.") from exc

        exp = int(payload.get("exp") or 0)
        if exp < int(datetime.now(UTC).timestamp()):
            raise VerificationBindingError("Enrollment session has expired.")

        rid = str(payload.get("rid") or "")
        bh = str(payload.get("bh") or "")
        if not rid or not bh:
            raise VerificationBindingError("Enrollment session cookie is incomplete.")
        return rid, bh

    def bind_enrollment_secret(
        self,
        db: Session,
        *,
        enrollment_secret: str,
        request_id: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> tuple[AdminVerificationRequest, str, dict[str, Any]]:
        """Validate out-of-band enrollment/handoff secret and return signed enrollment cookie."""
        if not enrollment_secret or not enrollment_secret.strip():
            raise VerificationBindingError("Enrollment secret is required.")
        binding_hash = hash_secret(enrollment_secret)

        stmt = select(AdminVerificationRequest).where(
            AdminVerificationRequest.enrollment_session_binding == binding_hash
        )
        if request_id and request_id.strip():
            stmt = stmt.where(AdminVerificationRequest.id == request_id.strip())
        req = db.scalar(stmt)
        if req is None:
            raise VerificationBindingError("Invalid enrollment secret.")

        now = datetime.now(UTC)
        if req.status not in ACTIVE_VERIFICATION_STATUSES:
            raise VerificationConflictError(f"Enrollment request is already {req.status}.")
        if _ensure_utc(req.expires_at) <= now:
            req.status = "EXPIRED"
            db.commit()
            raise VerificationExpiredError("Enrollment request has expired.")

        cookie_val = self.create_enrollment_cookie_value(
            request_id=req.id,
            binding_hash=req.enrollment_session_binding,
        )
        audit_service.record_audit_event(
            db,
            actor_user_id=req.target_user_id,
            organization_id=req.organization_id,
            repository_id=None,
            action="admin.enrollment.session_bound",
            target_type="admin_verification_request",
            target_id=req.id,
            metadata={"request_type": req.request_type},
            ip_address=ip_address,
            user_agent=user_agent,
            status="success",
        )
        db.commit()
        return req, cookie_val, self._serialize_preview(db, req)

    def assert_enrollment_cookie_matches(
        self,
        db: Session,
        *,
        request_id: str,
        cookie_val: str | None,
        for_update: bool = False,
    ) -> AdminVerificationRequest:
        """Verify caller holds a signed enrollment cookie strictly bound to request_id."""
        cookie_rid, cookie_bh = self.parse_enrollment_cookie_value(cookie_val)
        if not hmac.compare_digest(cookie_rid, request_id):
            raise VerificationBindingError("Enrollment session does not match this request.")

        stmt = select(AdminVerificationRequest).where(AdminVerificationRequest.id == request_id)
        if for_update:
            stmt = stmt.with_for_update()
        req = db.scalar(stmt)
        if req is None:
            raise VerificationNotFoundError("Verification request not found.")
        if not hmac.compare_digest(cookie_bh, req.enrollment_session_binding):
            raise VerificationBindingError("Enrollment session binding mismatch.")

        now = datetime.now(UTC)
        if _ensure_utc(req.expires_at) <= now and req.status in ACTIVE_VERIFICATION_STATUSES:
            req.status = "EXPIRED"
            db.commit()
            raise VerificationExpiredError("Verification request has expired.")
        return req

    def get_status(
        self,
        db: Session,
        *,
        request_id: str,
        caller_user: User | None = None,
        cookie_val: str | None = None,
    ) -> dict[str, Any]:
        """Return verification status only to the bound enrollment session or owning user."""
        req = db.get(AdminVerificationRequest, request_id)
        if req is None:
            raise VerificationNotFoundError("Verification request not found.")

        authorized = False
        if cookie_val:
            try:
                cookie_rid, cookie_bh = self.parse_enrollment_cookie_value(cookie_val)
                if hmac.compare_digest(cookie_rid, req.id) and hmac.compare_digest(
                    cookie_bh, req.enrollment_session_binding
                ):
                    authorized = True
            except VerificationBindingError:
                pass
        if not authorized and caller_user is not None and (
            caller_user.id == req.target_user_id or caller_user.platform_role == "super_admin"
        ):
            authorized = True

        if not authorized:
            raise VerificationBindingError("Not authorized to inspect this verification request.")
        return self._serialize_preview(db, req)

    def mark_enrollment_in_progress(
        self,
        db: Session,
        *,
        request_id: str,
        cookie_val: str | None,
    ) -> AdminVerificationRequest:
        """Atomically transition APPROVED -> ENROLLMENT_IN_PROGRESS (or resume if already in progress)."""
        req = self.assert_enrollment_cookie_matches(
            db,
            request_id=request_id,
            cookie_val=cookie_val,
            for_update=True,
        )
        if req.status == "ENROLLMENT_IN_PROGRESS":
            return req
        if req.status != "APPROVED":
            raise VerificationConflictError(
                f"Request must be APPROVED before passkey registration (current status: {req.status})."
            )
        res = db.execute(
            update(AdminVerificationRequest)
            .where(
                AdminVerificationRequest.id == req.id,
                AdminVerificationRequest.status == "APPROVED",
            )
            .values(status="ENROLLMENT_IN_PROGRESS")
        )
        if res.rowcount != 1:
            db.rollback()
            raise VerificationConflictError("Verification request was concurrently modified.")
        db.commit()
        db.refresh(req)
        return req


admin_verification_service = AdminVerificationService()
