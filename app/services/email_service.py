import html
import logging
import smtplib
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "templates" / "email"


def _load_template(name: str) -> str:
    return (_TEMPLATE_DIR / name).read_text(encoding="utf-8")


def _fmt_utc(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


class EmailService:
    """Transactional email delivery service.

    Admin verification emails strictly resolve their recipient from
    ``settings.effective_admin_verification_email`` and never accept a caller-supplied address.
    """

    @staticmethod
    def is_smtp_configured() -> bool:
        return bool((settings.SMTP_HOST or "").strip())

    def _send_message(self, msg: EmailMessage) -> None:
        if not self.is_smtp_configured():
            raise RuntimeError("SMTP_HOST is not configured; cannot deliver security email.")
        with smtplib.SMTP(
            settings.SMTP_HOST.strip(),
            int(settings.SMTP_PORT),
            timeout=10.0,
        ) as server:
            if settings.SMTP_USE_TLS:
                server.starttls()
            if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
            server.send_message(msg)

    def send_invitation_email(
        self,
        *,
        to_email: str,
        organization_name: str,
        repository_full_name: str,
        role: str,
        inviter_username: str,
        invitation_url: str,
    ) -> bool:
        """Send repository invitation email via SMTP when configured; log safely otherwise."""
        subject = f"CodeSentinel AI Invitation: {repository_full_name} ({role})"
        body = (
            f"Hello,\n\n"
            f"@{inviter_username} has invited you to join '{repository_full_name}' "
            f"in organization '{organization_name}' as a {role} on CodeSentinel AI.\n\n"
            f"Accept your invitation by signing in with GitHub at:\n"
            f"{invitation_url}\n\n"
            f"This invitation is single-use and expires in {settings.INVITATION_EXPIRE_DAYS} day(s).\n"
        )

        if not self.is_smtp_configured():
            logger.info(
                "SMTP not configured; skipping outbound email for invitation to %s (repo=%s)",
                to_email,
                repository_full_name,
            )
            return False

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.SMTP_FROM_EMAIL
        msg["To"] = to_email
        msg.set_content(body)

        try:
            self._send_message(msg)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to send invitation email to %s: %s", to_email, exc)
            return False

    def send_admin_verification_email(
        self,
        *,
        request_id: str,
        operation_type: str,
        target_email: str,
        requested_role: str,
        organization_name: str | None,
        requested_at: datetime,
        expires_at: datetime,
        approval_url: str,
    ) -> str:
        """Send an Admin approval email EXCLUSIVELY to ADMIN_VERIFICATION_EMAIL_ID.

        Deliberately accepts no ``to_email`` parameter and raises on config or SMTP errors.
        Returns the resolved recipient address solely for non-sensitive operational confirmation.
        """
        recipient = settings.effective_admin_verification_email
        subject = f"[CodeSentinel AI] Admin Approval Required: {operation_type}"

        org_line = f"Organization:   {organization_name}\n" if organization_name else ""
        org_html_row = (
            f'<tr><td style="padding:6px 0; color:#94a3b8;">Organization</td>'
            f'<td style="padding:6px 0; color:#f8fafc; font-weight:600;">'
            f"{html.escape(organization_name)}</td></tr>"
            if organization_name
            else ""
        )

        ctx_txt = {
            "operation_type": operation_type,
            "target_email": target_email,
            "requested_role": requested_role,
            "organization_line": org_line,
            "request_id": request_id,
            "requested_at": _fmt_utc(requested_at),
            "expires_at": _fmt_utc(expires_at),
            "approval_url": approval_url,
        }
        ctx_html = {
            "operation_type": html.escape(operation_type),
            "target_email": html.escape(target_email),
            "requested_role": html.escape(requested_role),
            "organization_html_row": org_html_row,
            "request_id": html.escape(request_id),
            "requested_at": html.escape(_fmt_utc(requested_at)),
            "expires_at": html.escape(_fmt_utc(expires_at)),
            "approval_url": html.escape(approval_url, quote=True),
        }

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.SMTP_FROM_EMAIL
        msg["To"] = recipient
        msg.set_content(_load_template("admin_verification.txt").format(**ctx_txt))
        msg.add_alternative(
            _load_template("admin_verification.html").format(**ctx_html),
            subtype="html",
        )

        self._send_message(msg)
        return recipient

    def send_admin_recovery_alert(
        self,
        *,
        target_email: str,
        requested_at: datetime,
        request_ip: str,
        reason: str | None,
    ) -> str:
        """Send an informational recovery alert EXCLUSIVELY to ADMIN_VERIFICATION_EMAIL_ID."""
        recipient = settings.effective_admin_verification_email
        subject = "[CodeSentinel AI] Alert: Admin Account Recovery Requested"
        safe_reason = (reason or "Not provided").strip()[:300]

        ctx_txt = {
            "target_email": target_email,
            "requested_at": _fmt_utc(requested_at),
            "request_ip": request_ip,
            "reason": safe_reason,
        }
        ctx_html = {k: html.escape(str(v)) for k, v in ctx_txt.items()}

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.SMTP_FROM_EMAIL
        msg["To"] = recipient
        msg.set_content(_load_template("admin_recovery_alert.txt").format(**ctx_txt))
        msg.add_alternative(
            _load_template("admin_recovery_alert.html").format(**ctx_html),
            subtype="html",
        )

        self._send_message(msg)
        return recipient


email_service = EmailService()
