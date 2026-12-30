from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.logging import get_log_context
from app.core.security import redact_secrets
from app.models import AuditLog, User

_SENSITIVE_KEY_PARTS = frozenset({
    "token",
    "secret",
    "password",
    "authorization",
    "api_key",
    "private_key",
    "cookie",
    "oauth_code",
    "auth_code",
    "authorization_code",
    "signature",
    "dsn",
    "encrypted",
    "challenge",
    "attestation",
    "assertion",
    "enrollment_secret",
    "handoff",
    "recovery_secret",
    "approval_token",
    "public_key",
})


def sanitize_audit_metadata(value: Any) -> Any:
    """Recursively scrub secrets and sensitive credential keys from audit metadata."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            key_lower = key_str.lower()
            if any(part in key_lower for part in _SENSITIVE_KEY_PARTS):
                cleaned[key_str] = "[REDACTED]"
            else:
                cleaned[key_str] = sanitize_audit_metadata(item)
        return cleaned
    if isinstance(value, list):
        return [sanitize_audit_metadata(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_audit_metadata(item) for item in value]
    if isinstance(value, str):
        return redact_secrets(value)
    return value


class AuditService:
    """Centralized audit trail writer, redactor, query engine, and retention helper."""

    @staticmethod
    def record_audit_event(
        db: Session,
        *,
        actor_user_id: int | None,
        organization_id: int | None,
        repository_id: int | None,
        action: str,
        target_type: str,
        target_id: str,
        metadata: dict[str, Any] | None = None,
        ip_address: str | None = None,
        request_id: str | None = None,
        user_agent: str | None = None,
        status: str | None = None,
    ) -> AuditLog:
        """Append an immutable, secret-redacted AuditLog entry with request context."""
        ctx = get_log_context()
        resolved_request_id = request_id or ctx.get("request_id")
        resolved_ip = ip_address or ctx.get("ip_address")
        sanitized_meta = sanitize_audit_metadata(dict(metadata or {}))
        entry = AuditLog(
            actor_user_id=actor_user_id,
            organization_id=organization_id,
            repository_id=repository_id,
            action=str(action)[:100],
            target_type=str(target_type)[:50],
            target_id=str(target_id)[:100],
            metadata_json=sanitized_meta if isinstance(sanitized_meta, dict) else {},
            ip_address=str(resolved_ip)[:64] if resolved_ip else None,
            request_id=str(resolved_request_id)[:64] if resolved_request_id else None,
            user_agent=str(user_agent)[:500] if user_agent else None,
            status=str(status)[:20] if status else None,
        )
        db.add(entry)
        return entry

    @staticmethod
    def list_audit_logs(
        db: Session,
        *,
        organization_id: int | None = None,
        repository_id: int | None = None,
        actor_user_id: int | None = None,
        action: str | None = None,
        target_type: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Query audit logs with optional tenant, actor, action, and time-window filters."""
        filters = []
        if organization_id is not None:
            filters.append(AuditLog.organization_id == organization_id)
        if repository_id is not None:
            filters.append(AuditLog.repository_id == repository_id)
        if actor_user_id is not None:
            filters.append(AuditLog.actor_user_id == actor_user_id)
        if action and action.strip():
            filters.append(AuditLog.action.ilike(f"%{action.strip()}%"))
        if target_type and target_type.strip():
            filters.append(AuditLog.target_type == target_type.strip())
        if since is not None:
            filters.append(AuditLog.created_at >= since)
        if until is not None:
            filters.append(AuditLog.created_at <= until)

        total = int(db.scalar(select(func.count(AuditLog.id)).where(*filters)) or 0)
        rows = db.execute(
            select(AuditLog, User.username)
            .outerjoin(User, User.id == AuditLog.actor_user_id)
            .where(*filters)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(limit)
            .offset(offset)
        ).all()

        items = [
            {
                "id": entry.id,
                "actor_user_id": entry.actor_user_id,
                "actor_username": actor_username,
                "organization_id": entry.organization_id,
                "repository_id": entry.repository_id,
                "action": entry.action,
                "target_type": entry.target_type,
                "target_id": entry.target_id,
                "metadata": dict(entry.metadata_json or {}),
                "ip_address": entry.ip_address,
                "request_id": entry.request_id,
                "created_at": entry.created_at,
            }
            for entry, actor_username in rows
        ]
        return items, total

    @staticmethod
    def prune_expired_audit_logs(
        db: Session,
        *,
        retention_days: int | None = None,
    ) -> int:
        """Delete audit log entries older than retention_days."""
        days = int(retention_days if retention_days is not None else settings.AUDIT_LOG_RETENTION_DAYS)
        days = max(1, days)
        cutoff = datetime.now(UTC) - timedelta(days=days)
        res = db.execute(delete(AuditLog).where(AuditLog.created_at < cutoff))
        db.commit()
        return int(res.rowcount or 0)


audit_service = AuditService()
