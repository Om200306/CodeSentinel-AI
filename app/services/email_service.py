import logging
import smtplib
from email.message import EmailMessage

from app.config import settings

logger = logging.getLogger(__name__)


class EmailService:
    """Transactional email delivery service with safe dev/non-SMTP fallback."""

    @staticmethod
    def is_smtp_configured() -> bool:
        return bool((settings.SMTP_HOST or "").strip())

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
            with smtplib.SMTP(settings.SMTP_HOST.strip(), int(settings.SMTP_PORT), timeout=10.0) as server:
                if settings.SMTP_USE_TLS:
                    server.starttls()
                if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
                    server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
                server.send_message(msg)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to send invitation email to %s: %s", to_email, exc)
            return False


email_service = EmailService()
