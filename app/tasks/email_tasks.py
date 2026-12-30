import base64
import logging
import smtplib
from datetime import UTC, datetime

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select, update

from app.celery_app import celery_app
from app.config import settings
from app.database.session import SessionLocal
from app.models import (
    ACTIVE_VERIFICATION_STATUSES,
    AdminVerificationRequest,
    Organization,
    User,
)
from app.services.audit_service import audit_service
from app.services.email_service import email_service

logger = logging.getLogger(__name__)


def _token_fernet() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(settings.effective_encryption_key_seed))


def encrypt_approval_token_for_queue(raw_token: str) -> str:
    """Encrypt raw approval token before placing it onto the Celery broker queue."""
    return _token_fernet().encrypt(raw_token.encode("utf-8")).decode("ascii")


def decrypt_approval_token_from_queue(ciphertext: str) -> str:
    """Decrypt approval token strictly inside worker memory right before SMTP send."""
    try:
        return _token_fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise RuntimeError("Failed to decrypt queued admin verification token.") from exc


def build_admin_approval_url(raw_token: str) -> str:
    """Build verification link placing the token in the URL fragment (#token=).

    Fragments are never sent to servers in HTTP requests, access logs, or Referer headers.
    """
    base = settings.effective_frontend_base_url
    return f"{base}/admin/verification/review#token={raw_token}"


@celery_app.task(
    name="codesentinel.tasks.send_admin_verification_email",
    bind=True,
    autoretry_for=(smtplib.SMTPException, OSError),
    retry_backoff=True,
    retry_backoff_max=120,
    retry_jitter=True,
    max_retries=5,
)
def send_admin_verification_email_task(
    self,
    request_id: str,
    encrypted_token: str,
) -> dict[str, object]:
    """Deliver an Admin verification email exclusively to ADMIN_VERIFICATION_EMAIL_ID."""
    db = SessionLocal()
    try:
        req = db.get(AdminVerificationRequest, request_id)
        if req is None:
            logger.warning("Admin verification request %s not found; skipping email.", request_id)
            return {"status": "missing", "request_id": request_id}

        # Idempotency: do not re-send already delivered or closed requests.
        if req.email_delivery_status == "sent":
            return {"status": "already_sent", "request_id": request_id}
        if req.status != "PENDING":
            return {"status": "skipped_non_pending", "request_id": request_id, "request_status": req.status}

        target_user = db.get(User, req.target_user_id)
        if target_user is None or not target_user.email:
            req.email_delivery_status = "failed"
            db.commit()
            return {"status": "failed_missing_target", "request_id": request_id}

        org_name: str | None = None
        if req.organization_id is not None:
            org = db.get(Organization, req.organization_id)
            org_name = org.name if org else None

        raw_token = decrypt_approval_token_from_queue(encrypted_token)
        approval_url = build_admin_approval_url(raw_token)
        req.email_attempts = int(req.email_attempts or 0) + 1
        db.commit()

        try:
            email_service.send_admin_verification_email(
                request_id=req.id,
                operation_type=req.request_type,
                target_email=target_user.email,
                requested_role=req.requested_role,
                organization_name=org_name,
                requested_at=req.created_at,
                expires_at=req.expires_at,
                approval_url=approval_url,
            )
        except (smtplib.SMTPException, OSError) as exc:
            is_final = self.request.retries >= self.max_retries
            if is_final:
                req.email_delivery_status = "failed"
                audit_service.record_audit_event(
                    db,
                    actor_user_id=None,
                    organization_id=req.organization_id,
                    repository_id=None,
                    action="admin.verification.email_failed",
                    target_type="admin_verification_request",
                    target_id=req.id,
                    metadata={"request_type": req.request_type, "attempts": req.email_attempts, "error": str(exc)[:200]},
                    status="failure",
                )
                db.commit()
            raise
        except RuntimeError as exc:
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
            return {"status": "failed", "request_id": request_id, "error": "email_config_error"}

        now = datetime.now(UTC)
        req.email_delivery_status = "sent"
        req.email_sent_at = now
        audit_service.record_audit_event(
            db,
            actor_user_id=None,
            organization_id=req.organization_id,
            repository_id=None,
            action="admin.verification.email_sent",
            target_type="admin_verification_request",
            target_id=req.id,
            metadata={"request_type": req.request_type, "attempts": req.email_attempts},
            status="success",
        )
        db.commit()
        return {"status": "sent", "request_id": request_id}
    finally:
        db.close()


@celery_app.task(
    name="codesentinel.tasks.send_admin_recovery_alert",
    bind=True,
    autoretry_for=(smtplib.SMTPException, OSError),
    retry_backoff=True,
    retry_backoff_max=120,
    retry_jitter=True,
    max_retries=3,
)
def send_admin_recovery_alert_task(
    self,
    target_email: str,
    requested_at_iso: str,
    request_ip: str,
    reason: str | None = None,
) -> dict[str, str]:
    """Send an informational recovery alert exclusively to ADMIN_VERIFICATION_EMAIL_ID."""
    requested_at = datetime.fromisoformat(requested_at_iso)
    email_service.send_admin_recovery_alert(
        target_email=target_email,
        requested_at=requested_at,
        request_ip=request_ip,
        reason=reason,
    )
    return {"status": "sent"}


@celery_app.task(
    name="codesentinel.tasks.expire_stale_admin_verifications",
    bind=True,
    autoretry_for=(),
)
def expire_stale_admin_verifications_task(self) -> dict[str, object]:
    """Sweep expired active AdminVerificationRequest records to EXPIRED."""
    db = SessionLocal()
    try:
        now = datetime.now(UTC)
        expired_ids = list(
            db.scalars(
                select(AdminVerificationRequest.id).where(
                    AdminVerificationRequest.status.in_(ACTIVE_VERIFICATION_STATUSES),
                    AdminVerificationRequest.expires_at <= now,
                )
            ).all()
        )
        if expired_ids:
            db.execute(
                update(AdminVerificationRequest)
                .where(AdminVerificationRequest.id.in_(expired_ids))
                .values(status="EXPIRED")
            )
            for rid in expired_ids:
                audit_service.record_audit_event(
                    db,
                    actor_user_id=None,
                    organization_id=None,
                    repository_id=None,
                    action="admin.verification.expired",
                    target_type="admin_verification_request",
                    target_id=rid,
                    metadata={},
                    status="warning",
                )
            db.commit()
        return {"status": "ok", "expired_count": len(expired_ids)}
    finally:
        db.close()
