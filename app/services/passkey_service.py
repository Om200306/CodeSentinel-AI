import base64
import json
import logging
import secrets
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.exceptions import (
    InvalidAuthenticationResponse,
    InvalidRegistrationResponse,
)
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from app.config import settings
from app.models import PasskeyCredential, User
from app.services.redis_service import get_redis_client

logger = logging.getLogger(__name__)

_CHALLENGE_PREFIX = "codesentinel:webauthn:challenge:"
_STEP_UP_PREFIX = "codesentinel:webauthn:stepup:"


class PasskeyVerificationError(ValueError):
    """Raised when a WebAuthn registration or authentication ceremony fails verification."""


class PasskeyCloneDetectedError(PasskeyVerificationError):
    """Raised when an authenticator signature counter regresses or fails to advance."""


class PasskeyInfrastructureError(RuntimeError):
    """Raised when required Redis challenge storage is unavailable (fail closed)."""


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _parse_transports(raw: list[str] | None) -> list[AuthenticatorTransport]:
    if not raw:
        return []
    parsed: list[AuthenticatorTransport] = []
    valid = {item.value: item for item in AuthenticatorTransport}
    for entry in raw:
        item = valid.get(str(entry).strip().lower())
        if item is not None:
            parsed.append(item)
    return parsed


@dataclass(slots=True)
class VerifiedPasskeyData:
    credential_id: str
    public_key: bytes
    sign_count: int
    aaguid: str | None
    backup_eligible: bool
    backup_state: bool
    device_type: str | None
    transports: list[str]


class PasskeyService:
    """WebAuthn/FIDO2 ceremony generator, verifier, and fail-closed Redis challenge store."""

    @staticmethod
    def _challenge_ttl() -> int:
        return max(60, int(settings.WEBAUTHN_CHALLENGE_EXPIRY_SECONDS))

    def _store_challenge(
        self,
        *,
        challenge: bytes,
        purpose: str,
        user_id: int | None = None,
        request_id: str | None = None,
    ) -> str:
        challenge_id = str(uuid4())
        payload = json.dumps(
            {
                "challenge": _b64u_encode(challenge),
                "purpose": purpose,
                "user_id": user_id,
                "request_id": request_id,
            },
            separators=(",", ":"),
        )
        client = None
        try:
            client = get_redis_client()
            client.setex(
                f"{_CHALLENGE_PREFIX}{challenge_id}",
                self._challenge_ttl(),
                payload,
            )
            return challenge_id
        except (RedisError, RuntimeError) as exc:
            logger.error("Redis unavailable while storing WebAuthn challenge; failing closed.")
            raise PasskeyInfrastructureError(
                "Authentication challenge service is temporarily unavailable."
            ) from exc
        finally:
            if client is not None:
                client.close()

    def _consume_challenge(
        self,
        *,
        challenge_id: str,
        expected_purpose: str,
        expected_user_id: int | None = None,
        expected_request_id: str | None = None,
    ) -> bytes:
        cleaned_id = (challenge_id or "").strip()
        if not cleaned_id:
            raise PasskeyVerificationError("Missing WebAuthn challenge identifier.")

        client = None
        try:
            client = get_redis_client()
            key = f"{_CHALLENGE_PREFIX}{cleaned_id}"
            raw = client.getdel(key)
        except (RedisError, RuntimeError) as exc:
            logger.error("Redis unavailable while consuming WebAuthn challenge; failing closed.")
            raise PasskeyInfrastructureError(
                "Authentication challenge service is temporarily unavailable."
            ) from exc
        finally:
            if client is not None:
                client.close()

        if not raw:
            raise PasskeyVerificationError("Challenge is invalid, expired, or already used.")

        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise PasskeyVerificationError("Malformed stored challenge.") from exc

        if data.get("purpose") != expected_purpose:
            raise PasskeyVerificationError("Challenge purpose mismatch.")
        if expected_user_id is not None and data.get("user_id") != expected_user_id:
            raise PasskeyVerificationError("Challenge user mismatch.")
        if expected_request_id is not None and data.get("request_id") != expected_request_id:
            raise PasskeyVerificationError("Challenge enrollment request mismatch.")

        challenge_b64 = str(data.get("challenge") or "")
        if not challenge_b64:
            raise PasskeyVerificationError("Stored challenge is empty.")
        return base64url_to_bytes(challenge_b64)

    def record_step_up(self, *, user_id: int, jti: str) -> int:
        """Record a short-lived fresh passkey verification proof for sensitive actions."""
        ttl = max(60, int(settings.ADMIN_STEP_UP_MAX_AGE_SECONDS))
        client = None
        try:
            client = get_redis_client()
            client.setex(f"{_STEP_UP_PREFIX}{user_id}:{jti}", ttl, "1")
            return ttl
        except (RedisError, RuntimeError) as exc:
            raise PasskeyInfrastructureError(
                "Step-up verification service is temporarily unavailable."
            ) from exc
        finally:
            if client is not None:
                client.close()

    def is_step_up_valid(self, *, user_id: int, jti: str | None) -> bool:
        """Verify caller completed a fresh passkey assertion within the step-up window."""
        if not jti:
            return False
        client = None
        try:
            client = get_redis_client()
            return bool(client.exists(f"{_STEP_UP_PREFIX}{user_id}:{jti}"))
        except (RedisError, RuntimeError):
            logger.warning("Redis unavailable during step-up check; failing closed.")
            return False
        finally:
            if client is not None:
                client.close()

    def generate_registration_options_for_user(
        self,
        db: Session,
        *,
        user: User,
        request_id: str,
    ) -> tuple[str, dict[str, Any]]:
        """Generate WebAuthn registration options requiring user verification."""
        existing = list(
            db.scalars(
                select(PasskeyCredential).where(
                    PasskeyCredential.user_id == user.id,
                    PasskeyCredential.revoked_at.is_(None),
                )
            ).all()
        )
        exclude = [
            PublicKeyCredentialDescriptor(
                id=base64url_to_bytes(cred.credential_id),
                transports=_parse_transports(cred.transports) or None,
            )
            for cred in existing
        ]

        user_handle = str(user.id).encode("utf-8")
        display_name = user.email or user.username
        challenge = secrets.token_bytes(32)
        options = generate_registration_options(
            rp_id=settings.WEBAUTHN_RP_ID.strip(),
            rp_name=settings.WEBAUTHN_RP_NAME.strip(),
            user_id=user_handle,
            user_name=user.email or user.username,
            user_display_name=display_name,
            challenge=challenge,
            timeout=self._challenge_ttl() * 1000,
            attestation=AttestationConveyancePreference.NONE,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            exclude_credentials=exclude or None,
        )
        challenge_id = self._store_challenge(
            challenge=challenge,
            purpose="register",
            user_id=user.id,
            request_id=request_id,
        )
        return challenge_id, json.loads(options_to_json(options))

    def verify_registration(
        self,
        *,
        user: User,
        request_id: str,
        challenge_id: str,
        credential: dict[str, Any],
    ) -> VerifiedPasskeyData:
        """Consume registration challenge and verify WebAuthn attestation with UV=required."""
        expected_challenge = self._consume_challenge(
            challenge_id=challenge_id,
            expected_purpose="register",
            expected_user_id=user.id,
            expected_request_id=request_id,
        )
        try:
            verified = verify_registration_response(
                credential=credential,
                expected_challenge=expected_challenge,
                expected_rp_id=settings.WEBAUTHN_RP_ID.strip(),
                expected_origin=settings.webauthn_allowed_origins_list,
                require_user_presence=True,
                require_user_verification=True,
            )
        except (InvalidRegistrationResponse, ValueError, TypeError, KeyError) as exc:
            raise PasskeyVerificationError(f"Passkey registration verification failed: {exc}") from exc

        if not verified.user_verified:
            raise PasskeyVerificationError("User verification is required for Admin passkeys.")

        raw_transports = (
            credential.get("response", {}).get("transports")
            if isinstance(credential.get("response"), dict)
            else None
        )
        transports = [
            str(t).strip().lower()
            for t in (raw_transports or [])
            if isinstance(t, str) and t.strip()
        ]
        device_type = (
            verified.credential_device_type.value
            if hasattr(verified.credential_device_type, "value")
            else str(verified.credential_device_type)
            if verified.credential_device_type is not None
            else None
        )
        return VerifiedPasskeyData(
            credential_id=_b64u_encode(verified.credential_id),
            public_key=verified.credential_public_key,
            sign_count=int(verified.sign_count or 0),
            aaguid=str(verified.aaguid) if verified.aaguid else None,
            backup_eligible=device_type == "multi_device",
            backup_state=bool(verified.credential_backed_up),
            device_type=device_type,
            transports=transports,
        )

    def generate_authentication_options(
        self,
        db: Session,
        *,
        purpose: str = "login",
        user: User | None = None,
        anti_enumeration_empty: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        """Generate WebAuthn assertion options with userVerification='required'."""
        allow_credentials: list[PublicKeyCredentialDescriptor] | None = None
        if anti_enumeration_empty:
            # Indistinguishable synthetic credential descriptor to avoid email enumeration.
            allow_credentials = [
                PublicKeyCredentialDescriptor(id=secrets.token_bytes(32))
            ]
        elif user is not None:
            creds = list(
                db.scalars(
                    select(PasskeyCredential).where(
                        PasskeyCredential.user_id == user.id,
                        PasskeyCredential.revoked_at.is_(None),
                    )
                ).all()
            )
            if creds:
                allow_credentials = [
                    PublicKeyCredentialDescriptor(
                        id=base64url_to_bytes(c.credential_id),
                        transports=_parse_transports(c.transports) or None,
                    )
                    for c in creds
                ]
            else:
                allow_credentials = [
                    PublicKeyCredentialDescriptor(id=secrets.token_bytes(32))
                ]

        challenge = secrets.token_bytes(32)
        options = generate_authentication_options(
            rp_id=settings.WEBAUTHN_RP_ID.strip(),
            challenge=challenge,
            timeout=self._challenge_ttl() * 1000,
            allow_credentials=allow_credentials,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        challenge_id = self._store_challenge(
            challenge=challenge,
            purpose=purpose,
            user_id=user.id if (user is not None and purpose == "step_up") else None,
        )
        return challenge_id, json.loads(options_to_json(options))

    def verify_authentication(
        self,
        *,
        purpose: str,
        challenge_id: str,
        credential: dict[str, Any],
        stored_credential: PasskeyCredential,
        expected_user_id: int | None = None,
    ) -> tuple[int, bool]:
        """Consume challenge and verify WebAuthn assertion, enforcing UV and sign_count."""
        expected_challenge = self._consume_challenge(
            challenge_id=challenge_id,
            expected_purpose=purpose,
            expected_user_id=expected_user_id,
        )
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=expected_challenge,
                expected_rp_id=settings.WEBAUTHN_RP_ID.strip(),
                expected_origin=settings.webauthn_allowed_origins_list,
                credential_public_key=bytes(stored_credential.public_key),
                credential_current_sign_count=int(stored_credential.sign_count or 0),
                require_user_verification=True,
            )
        except (InvalidAuthenticationResponse, ValueError, TypeError, KeyError) as exc:
            msg = str(exc)
            if "sign count" in msg.lower():
                raise PasskeyCloneDetectedError(
                    "Authenticator signature counter anomaly detected; credential rejected."
                ) from exc
            raise PasskeyVerificationError(f"Passkey authentication failed: {msg}") from exc

        if not verified.user_verified:
            raise PasskeyVerificationError("User verification is required for Admin authentication.")

        new_count = int(verified.new_sign_count or 0)
        current_count = int(stored_credential.sign_count or 0)
        if current_count > 0 and new_count <= current_count:
            raise PasskeyCloneDetectedError(
                "Authenticator signature counter did not advance; possible cloned credential."
            )
        return new_count, bool(verified.credential_backed_up)


passkey_service = PasskeyService()
