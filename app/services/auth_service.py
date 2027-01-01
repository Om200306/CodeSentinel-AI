import base64
import hashlib
import hmac
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlparse
from uuid import uuid4

import httpx
import jwt
from cryptography.fernet import Fernet, InvalidToken
from github.GithubException import GithubException
from jwt import InvalidTokenError
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import settings
from app.core.security import (
    ACCESS_COOKIE_NAME,
    ENROLL_COOKIE_NAME,  # noqa: F401
    REFRESH_COOKIE_NAME,  # noqa: F401
)
from app.models import AuthSession, OrganizationMember, User
from app.services.github_service import github_services
from app.services.redis_service import get_redis_client
from app.services.repository_service import repository_service

logger = logging.getLogger(__name__)

_OAUTH_STATE_TTL_SECONDS = 600


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _fernet_instance() -> Fernet:
    key_bytes = base64.urlsafe_b64encode(settings.effective_encryption_key_seed)
    return Fernet(key_bytes)


class AuthService:
    """Application authentication, GitHub OAuth, JWT/session management, and token encryption."""

    @staticmethod
    def encrypt_github_token(token: str) -> str:
        """Encrypt a GitHub OAuth/PAT token at rest before storing in PostgreSQL."""
        cleaned = token.strip()
        if not cleaned:
            raise ValueError("Cannot encrypt an empty GitHub token.")
        return _fernet_instance().encrypt(cleaned.encode("utf-8")).decode("ascii")

    @staticmethod
    def decrypt_github_token(ciphertext: str | None) -> str | None:
        """Decrypt a stored GitHub token for server-side API calls."""
        if not ciphertext:
            return None
        try:
            return _fernet_instance().decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken:
            logger.warning("Failed to decrypt stored GitHub token (key mismatch or corrupted token).")
            return None

    @staticmethod
    def validate_redirect_uri(redirect_uri: str | None) -> str:
        """Validate a frontend post-login redirect URI against an explicit origin allowlist."""
        default_uri = settings.FRONTEND_URL.strip().rstrip("/") or "http://localhost:5173"
        if not redirect_uri or not redirect_uri.strip():
            return default_uri

        candidate = redirect_uri.strip()
        parsed = urlparse(candidate)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Invalid redirect URI.")

        candidate_origin = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        if candidate_origin not in settings.allowed_redirect_origins:
            raise ValueError("Redirect URI origin is not allowed.")
        return candidate

    def create_oauth_state(self, redirect_uri: str | None = None) -> str:
        """Create a signed, expiring OAuth state token bound to a validated redirect URI."""
        safe_redirect = self.validate_redirect_uri(redirect_uri)
        nonce = secrets.token_urlsafe(24)
        nonce_tracked = self._store_oauth_nonce(nonce)
        exp = int((datetime.now(UTC) + timedelta(seconds=_OAUTH_STATE_TTL_SECONDS)).timestamp())
        payload = {
            "nonce": nonce,
            "nonce_tracked": nonce_tracked,
            "redirect_uri": safe_redirect,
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

    def validate_oauth_state(self, state: str) -> str:
        """Verify OAuth state signature, expiry, replay nonce, and return validated redirect URI."""
        if not state or "." not in state:
            raise ValueError("Invalid OAuth state parameter.")

        payload_b64, sig = state.rsplit(".", 1)
        expected_sig = hmac.new(
            settings.effective_jwt_secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            raise ValueError("Invalid OAuth state signature.")

        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        try:
            payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception as exc:
            raise ValueError("Malformed OAuth state payload.") from exc

        exp = int(payload.get("exp") or 0)
        if exp < int(datetime.now(UTC).timestamp()):
            raise ValueError("OAuth state has expired.")

        nonce = str(payload.get("nonce") or "")
        if not nonce:
            raise ValueError("OAuth state is missing nonce.")
        if payload.get("nonce_tracked") and not self._consume_oauth_nonce(nonce):
            raise ValueError("OAuth state has already been used or is invalid.")

        return self.validate_redirect_uri(payload.get("redirect_uri"))

    def build_github_authorize_url(self, redirect_uri: str | None = None) -> tuple[str, str]:
        """Build GitHub OAuth authorization URL with validated state."""
        client_id = settings.GITHUB_OAUTH_CLIENT_ID.strip()
        if not client_id:
            raise RuntimeError("GitHub OAuth is not configured (GITHUB_OAUTH_CLIENT_ID missing).")

        state = self.create_oauth_state(redirect_uri)
        params = {
            "client_id": client_id,
            "redirect_uri": settings.GITHUB_OAUTH_REDIRECT_URI.strip(),
            "scope": settings.GITHUB_OAUTH_SCOPES.strip(),
            "state": state,
        }
        return f"https://github.com/login/oauth/authorize?{urlencode(params)}", state

    def exchange_github_code(self, code: str) -> str:
        """Exchange a GitHub OAuth authorization code for a GitHub access token."""
        client_id = settings.GITHUB_OAUTH_CLIENT_ID.strip()
        client_secret = settings.GITHUB_OAUTH_CLIENT_SECRET.strip()
        if not client_id or not client_secret:
            raise RuntimeError("GitHub OAuth credentials are not configured.")

        try:
            with httpx.Client(timeout=10.0) as client:
                response = client.post(
                    "https://github.com/login/oauth/access_token",
                    headers={"Accept": "application/json"},
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "code": code,
                        "redirect_uri": settings.GITHUB_OAUTH_REDIRECT_URI.strip(),
                    },
                )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError("Failed to exchange GitHub OAuth code.") from exc

        if data.get("error") or not data.get("access_token"):
            raise ValueError(data.get("error_description") or "GitHub OAuth authorization failed.")
        return str(data["access_token"])

    def complete_github_oauth(
        self,
        *,
        db: Session,
        code: str,
        state: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[User, str, str, str]:
        """Validate OAuth state, fetch GitHub user, persist encrypted token, and create session."""
        redirect_uri = self.validate_oauth_state(state)
        gh_access_token = self.exchange_github_code(code)

        try:
            identity = github_services.get_user_by_token(gh_access_token)
        except GithubException as exc:
            raise RuntimeError("Failed to fetch GitHub user profile after OAuth exchange.") from exc

        encrypted_token = self.encrypt_github_token(gh_access_token)
        user = repository_service.register_user_from_identity(
            db=db,
            github_user_id=identity["github_user_id"],
            username=identity["username"],
            email=identity.get("email"),
            email_verified=identity.get("email_verified"),
            avatar_url=identity.get("avatar_url"),
            encrypted_github_token=encrypted_token,
            record_login=True,
        )
        if self.is_passkey_required_for_user(db, user):
            raise PermissionError(
                "Administrative accounts must sign in using a registered passkey."
            )
        if not user.is_active:
            raise PermissionError("User account is deactivated.")

        access_token, refresh_token = self.create_session_tokens(
            db=db,
            user=user,
            user_agent=user_agent,
            ip_address=ip_address,
            auth_method="github_oauth",
            user_verified=False,
        )
        return user, access_token, refresh_token, redirect_uri

    @staticmethod
    def is_admin_account(db: Session, user: User) -> bool:
        """Return True if the user holds any platform or organization administrative role."""
        if getattr(user, "platform_role", "user") == "super_admin":
            return True
        if getattr(user, "role", "developer") == "admin":
            return True
        has_org_admin = db.scalar(
            select(OrganizationMember.id).where(
                OrganizationMember.user_id == user.id,
                OrganizationMember.role == "org_admin",
                OrganizationMember.status == "active",
            )
        )
        return has_org_admin is not None

    @staticmethod
    def is_passkey_required_for_user(db: Session, user: User) -> bool:
        """Return True if this account is locked to passkey-only authentication."""
        return getattr(user, "auth_policy", "github_oauth") == "passkey_only"

    @staticmethod
    def create_access_token(
        user: User,
        *,
        jti: str | None = None,
        auth_method: str = "github_oauth",
        user_verified: bool = False,
        auth_time: int | None = None,
        sid: int | None = None,
    ) -> str:
        """Issue a signed short-lived CodeSentinel JWT access token."""
        now = datetime.now(UTC)
        now_ts = int(now.timestamp())
        exp = now + timedelta(minutes=max(1, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES)))
        amr = ["webauthn", "uv"] if (auth_method == "passkey" and user_verified) else [auth_method]
        payload: dict[str, Any] = {
            "sub": str(user.id),
            "username": user.username,
            "role": user.role,
            "platform_role": user.platform_role,
            "type": "access",
            "auth_method": auth_method,
            "amr": amr,
            "auth_time": auth_time if auth_time is not None else now_ts,
            "jti": jti or str(uuid4()),
            "iat": now_ts,
            "exp": int(exp.timestamp()),
        }
        if sid is not None:
            payload["sid"] = sid
        return jwt.encode(
            payload,
            settings.effective_jwt_secret,
            algorithm=settings.JWT_ALGORITHM,
        )

    def decode_access_token(self, token: str) -> dict[str, Any]:
        """Validate JWT signature, expiration, token type, and revocation status."""
        try:
            payload = jwt.decode(
                token,
                settings.effective_jwt_secret,
                algorithms=[settings.JWT_ALGORITHM],
            )
        except InvalidTokenError as exc:
            raise ValueError("Invalid or expired authentication token.") from exc

        if payload.get("type") != "access" or not payload.get("sub"):
            raise ValueError("Invalid authentication token payload.")

        jti = str(payload.get("jti") or "")
        if jti and self.is_jti_revoked(jti):
            raise ValueError("Authentication token has been revoked.")

        return payload

    def create_session_tokens(
        self,
        *,
        db: Session,
        user: User,
        user_agent: str | None = None,
        ip_address: str | None = None,
        auth_method: str = "github_oauth",
        user_verified: bool = False,
        authenticated_at: datetime | None = None,
    ) -> tuple[str, str]:
        """Create a persistent AuthSession and return (access_token, refresh_token)."""
        jti = str(uuid4())
        refresh_token = secrets.token_urlsafe(48)
        now = datetime.now(UTC)
        auth_dt = authenticated_at or now
        expires_at = now + timedelta(days=max(1, int(settings.REFRESH_TOKEN_EXPIRE_DAYS)))

        session_row = AuthSession(
            user_id=user.id,
            token_jti=jti,
            refresh_token_hash=_hash_token(refresh_token),
            expires_at=expires_at,
            user_agent=(user_agent or "")[:500] or None,
            ip_address=(ip_address or "")[:64] or None,
            auth_method=auth_method,
            authenticated_at=auth_dt,
            user_verified=bool(user_verified),
        )
        try:
            db.add(session_row)
            db.commit()
            db.refresh(session_row)
        except Exception:
            db.rollback()
            raise

        access_token = self.create_access_token(
            user,
            jti=jti,
            auth_method=auth_method,
            user_verified=user_verified,
            auth_time=int(_ensure_utc(auth_dt).timestamp()),
            sid=session_row.id,
        )
        return access_token, refresh_token

    def refresh_session_tokens(
        self,
        *,
        db: Session,
        refresh_token: str,
        user_agent: str | None = None,
        ip_address: str | None = None,
        require_passkey: bool = False,
    ) -> tuple[User, str, str]:
        """Rotate a valid refresh session and return (user, new_access_token, new_refresh_token)."""
        token_hash = _hash_token(refresh_token)
        session_row = db.scalar(
            select(AuthSession).where(AuthSession.refresh_token_hash == token_hash)
        )
        if session_row is None:
            raise ValueError("Invalid refresh token.")

        now = datetime.now(UTC)
        if session_row.revoked_at is not None:
            # Reuse of a rotated/revoked refresh token revokes all active sessions for safety.
            self.revoke_all_user_sessions(db=db, user_id=session_row.user_id)
            raise ValueError("Refresh token has been revoked.")

        if _ensure_utc(session_row.expires_at) <= now:
            raise ValueError("Refresh token has expired.")

        user = db.get(User, session_row.user_id)
        if user is None or not user.is_active:
            raise PermissionError("User account is unavailable or deactivated.")

        session_method = getattr(session_row, "auth_method", "github_oauth")
        session_uv = bool(getattr(session_row, "user_verified", False))
        session_auth_at = getattr(session_row, "authenticated_at", None) or session_row.created_at
        if require_passkey and (session_method != "passkey" or not session_uv):
            raise PermissionError("A passkey-authenticated session is required.")
        if not require_passkey and self.is_passkey_required_for_user(db, user) and session_method != "passkey":
            raise PermissionError("Administrative accounts must sign in using a registered passkey.")

        try:
            session_row.revoked_at = now
            self.revoke_jti(session_row.token_jti)
            db.commit()
        except Exception:
            db.rollback()
            raise

        new_access, new_refresh = self.create_session_tokens(
            db=db,
            user=user,
            user_agent=user_agent,
            ip_address=ip_address,
            auth_method=session_method,
            user_verified=session_uv,
            authenticated_at=session_auth_at,
        )
        return user, new_access, new_refresh

    def revoke_session(
        self,
        *,
        db: Session,
        refresh_token: str | None = None,
        access_jti: str | None = None,
        user_id: int | None = None,
    ) -> None:
        """Revoke refresh session(s) and blacklist access token JTI on logout."""
        now = datetime.now(UTC)
        if access_jti:
            self.revoke_jti(access_jti)

        try:
            if refresh_token:
                session_row = db.scalar(
                    select(AuthSession).where(
                        AuthSession.refresh_token_hash == _hash_token(refresh_token)
                    )
                )
                if session_row is not None and session_row.revoked_at is None:
                    session_row.revoked_at = now
                    self.revoke_jti(session_row.token_jti)
            elif access_jti:
                session_row = db.scalar(
                    select(AuthSession).where(AuthSession.token_jti == access_jti)
                )
                if session_row is not None and session_row.revoked_at is None:
                    session_row.revoked_at = now
            elif user_id is not None:
                self.revoke_all_user_sessions(db=db, user_id=user_id)
                return
            db.commit()
        except Exception:
            db.rollback()
            raise

    def revoke_all_user_sessions(self, *, db: Session, user_id: int) -> None:
        """Revoke all active sessions for a user (used on deactivation or token reuse)."""
        now = datetime.now(UTC)
        active_jtis = list(
            db.scalars(
                select(AuthSession.token_jti).where(
                    AuthSession.user_id == user_id,
                    AuthSession.revoked_at.is_(None),
                )
            ).all()
        )
        for jti in active_jtis:
            self.revoke_jti(jti)

        try:
            db.execute(
                update(AuthSession)
                .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            db.commit()
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def revoke_jti(jti: str) -> None:
        """Record an access token JTI as revoked in Redis when Redis is available."""
        if not jti:
            return
        ttl = max(60, int(settings.ACCESS_TOKEN_EXPIRE_MINUTES) * 60)
        client = None
        try:
            client = get_redis_client()
            client.setex(f"codesentinel:revoked_jti:{jti}", ttl, "1")
        except (RedisError, RuntimeError):
            logger.debug("Redis unavailable while revoking JTI=%s", jti)
        finally:
            if client is not None:
                client.close()

    @staticmethod
    def is_jti_revoked(jti: str) -> bool:
        """Check whether an access token JTI has been revoked in Redis."""
        if not jti:
            return False
        client = None
        try:
            client = get_redis_client()
            return bool(client.exists(f"codesentinel:revoked_jti:{jti}"))
        except (RedisError, RuntimeError):
            if settings.effective_revocation_fail_closed:
                logger.warning("Redis unavailable during JTI revocation check; failing closed.")
                return True
            return False
        finally:
            if client is not None:
                client.close()

    @staticmethod
    def _store_oauth_nonce(nonce: str) -> bool:
        client = None
        try:
            client = get_redis_client()
            client.setex(f"codesentinel:oauth_nonce:{nonce}", _OAUTH_STATE_TTL_SECONDS, "1")
            return True
        except (RedisError, RuntimeError):
            # Stateless HMAC signature and expiry remain active when Redis is offline.
            logger.debug("Redis unavailable while storing OAuth state nonce")
            return False
        finally:
            if client is not None:
                client.close()

    @staticmethod
    def _consume_oauth_nonce(nonce: str) -> bool:
        client = None
        try:
            client = get_redis_client()
            key = f"codesentinel:oauth_nonce:{nonce}"
            deleted = client.delete(key)
            # If Redis has the key, it must delete 1 (prevents replay).
            # If Redis didn't store it (e.g. Redis came up mid-flow), allow HMAC check.
            return bool(deleted)
        except (RedisError, RuntimeError):
            return True
        finally:
            if client is not None:
                client.close()


auth_service = AuthService()
