import base64
import hashlib
import hmac
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import jwt
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    GitHubInstallation,
    Organization,
    Repository,
    User,
)
from app.services.audit_service import audit_service
from app.services.authorization_service import authorization_service
from app.services.job_service import job_service
from app.services.redis_service import get_redis_client

logger = logging.getLogger(__name__)

_GITHUB_API_BASE = "https://api.github.com"
_INSTALL_STATE_TTL_SECONDS = 900
_WEBHOOK_DELIVERY_TTL_SECONDS = 86400
_APP_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


class GitHubAppService:
    """GitHub App JWT generation, installation token minting/caching, and webhook handling."""

    @staticmethod
    def _record_audit(
        db: Session,
        *,
        actor_user_id: int | None,
        organization_id: int | None,
        repository_id: int | None,
        action: str,
        target_type: str,
        target_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        audit_service.record_audit_event(
            db,
            actor_user_id=actor_user_id,
            organization_id=organization_id,
            repository_id=repository_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            metadata=metadata,
        )

    @staticmethod
    def _load_private_key() -> str:
        raw = (settings.GITHUB_APP_PRIVATE_KEY or "").strip()
        if raw:
            return raw.replace("\\n", "\n")
        key_path = (settings.GITHUB_APP_PRIVATE_KEY_PATH or "").strip()
        if key_path:
            path = Path(key_path)
            if path.is_file():
                return path.read_text(encoding="utf-8")
        raise RuntimeError(
            "GitHub App private key is not configured (GITHUB_APP_PRIVATE_KEY / GITHUB_APP_PRIVATE_KEY_PATH)."
        )

    def create_app_jwt(self) -> str:
        """Mint a short-lived RS256 GitHub App JWT (max 10 minutes)."""
        app_id = (settings.GITHUB_APP_ID or "").strip()
        if not app_id:
            raise RuntimeError("GITHUB_APP_ID is not configured.")
        private_key = self._load_private_key()
        now = int(datetime.now(UTC).timestamp())
        payload = {
            "iat": now - 60,
            "exp": now + 540,
            "iss": app_id,
        }
        return jwt.encode(payload, private_key, algorithm="RS256")

    def build_installation_setup_url(
        self,
        *,
        organization_id: int,
        actor_user_id: int,
    ) -> tuple[str, str]:
        """Create an HMAC-signed setup state and GitHub App installation URL."""
        slug = (settings.GITHUB_APP_SLUG or "").strip()
        if not slug:
            raise RuntimeError("GITHUB_APP_SLUG is not configured.")

        exp = int((datetime.now(UTC) + timedelta(seconds=_INSTALL_STATE_TTL_SECONDS)).timestamp())
        payload = {
            "org_id": organization_id,
            "actor_id": actor_user_id,
            "nonce": secrets.token_urlsafe(16),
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
        state = f"{payload_b64}.{sig}"
        url = f"https://github.com/apps/{slug}/installations/new?{urlencode({'state': state})}"
        return url, state

    @staticmethod
    def validate_installation_state(state: str, *, expected_org_id: int) -> dict[str, Any]:
        """Validate HMAC signature, expiry, and organization binding on GitHub App setup state."""
        if not state or "." not in state:
            raise ValueError("Invalid GitHub App installation state.")
        payload_b64, sig = state.rsplit(".", 1)
        expected_sig = hmac.new(
            settings.effective_jwt_secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            raise ValueError("Invalid GitHub App installation state signature.")

        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        try:
            payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception as exc:
            raise ValueError("Malformed GitHub App installation state.") from exc

        if int(payload.get("exp") or 0) < int(datetime.now(UTC).timestamp()):
            raise ValueError("GitHub App installation state has expired.")
        if int(payload.get("org_id") or 0) != expected_org_id:
            raise PermissionError("Installation state does not match target organization.")
        return payload

    def fetch_installation_metadata(self, installation_id: int) -> dict[str, Any]:
        """Fetch GitHub App installation account and permissions from GitHub API."""
        app_jwt = self.create_app_jwt()
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(
                    f"{_GITHUB_API_BASE}/app/installations/{installation_id}",
                    headers={
                        **_APP_HEADERS,
                        "Authorization": f"Bearer {app_jwt}",
                    },
                )
            if resp.status_code == 404:
                raise LookupError(f"GitHub App installation {installation_id} not found.")
            resp.raise_for_status()
            data = resp.json()
        except LookupError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError("Failed to fetch GitHub App installation metadata.") from exc

        account = data.get("account") or {}
        suspended_at = data.get("suspended_at")
        return {
            "installation_id": int(data.get("id") or installation_id),
            "account_login": str(account.get("login") or "unknown"),
            "account_type": str(account.get("type") or "Organization"),
            "status": "suspended" if suspended_at else "active",
            "permissions": dict(data.get("permissions") or {}),
        }

    def link_installation_to_organization(
        self,
        db: Session,
        *,
        organization_id: int,
        installation_id: int,
        actor_user: User,
        state: str | None = None,
    ) -> GitHubInstallation:
        """Link or update a GitHub App installation for an active organization."""
        org = db.get(Organization, organization_id)
        if org is None or org.status == "deleted":
            raise LookupError("Organization not found.")
        if org.status != "active":
            raise PermissionError("Organization is currently suspended.")

        if state:
            self.validate_installation_state(state, expected_org_id=organization_id)

        existing = db.scalar(
            select(GitHubInstallation).where(
                GitHubInstallation.installation_id == installation_id
            )
        )
        if existing is not None and existing.organization_id != organization_id and existing.status != "deleted":
            raise ValueError("This GitHub App installation is already linked to another organization.")

        meta = self.fetch_installation_metadata(installation_id)
        now = datetime.now(UTC)

        try:
            if existing is None:
                inst = GitHubInstallation(
                    organization_id=organization_id,
                    installation_id=meta["installation_id"],
                    account_login=meta["account_login"],
                    account_type=meta["account_type"],
                    status=meta["status"],
                    permissions=meta["permissions"],
                    created_at=now,
                    updated_at=now,
                )
                db.add(inst)
                db.flush()
            else:
                existing.organization_id = organization_id
                existing.account_login = meta["account_login"]
                existing.account_type = meta["account_type"]
                existing.status = meta["status"]
                existing.permissions = meta["permissions"]
                existing.updated_at = now
                inst = existing

            self._record_audit(
                db,
                actor_user_id=actor_user.id,
                organization_id=organization_id,
                repository_id=None,
                action="github_app.installation_linked",
                target_type="github_installation",
                target_id=str(inst.id),
                metadata={
                    "installation_id": inst.installation_id,
                    "account_login": inst.account_login,
                    "status": inst.status,
                },
            )
            db.commit()
            db.refresh(inst)
            return inst
        except IntegrityError as exc:
            db.rollback()
            raise ValueError("Failed to link GitHub App installation due to conflict.") from exc
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def _token_cache_key(installation_id: int, github_repo_id: int | None) -> str:
        scope = str(github_repo_id) if github_repo_id is not None else "all"
        return f"codesentinel:gh_app_tok:{installation_id}:{scope}"

    def invalidate_installation_tokens(self, *, installation_id: int) -> None:
        client = None
        try:
            client = get_redis_client()
            keys = list(
                client.scan_iter(
                    match=f"codesentinel:gh_app_tok:{installation_id}:*",
                    count=100,
                )
            )
            if keys:
                client.delete(*keys)
        except (RedisError, RuntimeError):
            pass
        finally:
            if client is not None:
                client.close()

    def _mint_installation_token_from_github(
        self,
        *,
        github_installation_id: int,
        github_repo_id: int | None = None,
    ) -> tuple[str, int]:
        app_jwt = self.create_app_jwt()
        body: dict[str, Any] = {}
        if github_repo_id is not None:
            body["repository_ids"] = [int(github_repo_id)]

        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(
                    f"{_GITHUB_API_BASE}/app/installations/{github_installation_id}/access_tokens",
                    headers={
                        **_APP_HEADERS,
                        "Authorization": f"Bearer {app_jwt}",
                    },
                    json=body if body else None,
                )
            if resp.status_code in (401, 403, 404):
                raise PermissionError(
                    f"GitHub App installation {github_installation_id} cannot mint access token (status={resp.status_code})."
                )
            resp.raise_for_status()
            data = resp.json()
        except PermissionError:
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError("Failed to mint GitHub App installation access token.") from exc

        token = str(data.get("token") or "").strip()
        if not token:
            raise RuntimeError("GitHub App access_tokens response omitted token.")

        ttl_seconds = 3000
        expires_raw = data.get("expires_at")
        if isinstance(expires_raw, str) and expires_raw.strip():
            try:
                exp_dt = datetime.fromisoformat(expires_raw)
                remaining = int((exp_dt - datetime.now(UTC)).total_seconds())
                ttl_seconds = max(60, min(remaining - 300, 3000))
            except ValueError:
                ttl_seconds = 3000
        return token, ttl_seconds

    def get_installation_access_token(
        self,
        db: Session,
        *,
        installation_pk: int,
        github_repo_id: int | None = None,
        required_capability: str | None = None,
        required_level: str = "read",
    ) -> str:
        """Return a cached or freshly minted least-privilege installation token."""
        inst = db.get(GitHubInstallation, installation_pk)
        if inst is None or inst.status == "deleted":
            raise LookupError("GitHub App installation not found.")
        if inst.status != "active":
            raise PermissionError(f"GitHub App installation is {inst.status}.")

        org = db.get(Organization, inst.organization_id)
        if org is None or org.status != "active":
            raise PermissionError("Organization is not active.")

        if required_capability and not self.check_installation_capability(
            inst,
            capability=required_capability,
            required_level=required_level,
        ):
            raise PermissionError(
                f"GitHub App installation lacks '{required_capability}:{required_level}' permission."
            )

        cache_key = self._token_cache_key(inst.installation_id, github_repo_id)
        client = None
        try:
            client = get_redis_client()
            cached = client.get(cache_key)
            if isinstance(cached, str) and cached.strip():
                return cached.strip()
        except (RedisError, RuntimeError):
            pass
        finally:
            if client is not None:
                client.close()

        token, ttl = self._mint_installation_token_from_github(
            github_installation_id=inst.installation_id,
            github_repo_id=github_repo_id,
        )

        client = None
        try:
            client = get_redis_client()
            client.setex(cache_key, ttl, token)
        except (RedisError, RuntimeError):
            pass
        finally:
            if client is not None:
                client.close()

        return token

    def get_repository_installation_token(
        self,
        db: Session,
        *,
        repository: Repository,
        required_capability: str = "contents",
        required_level: str = "read",
    ) -> str:
        """Resolve installation access token for a repository, verifying capability ceiling."""
        if repository.github_installation_id is None:
            raise LookupError("Repository is not linked to a GitHub App installation.")
        return self.get_installation_access_token(
            db,
            installation_pk=repository.github_installation_id,
            github_repo_id=repository.github_repo_id,
            required_capability=required_capability,
            required_level=required_level,
        )

    @staticmethod
    def check_installation_capability(
        installation: GitHubInstallation,
        *,
        capability: str,
        required_level: str = "read",
    ) -> bool:
        """Ensure CodeSentinel never grants capabilities exceeding the GitHub App installation."""
        perms = installation.permissions or {}
        granted = str(perms.get(capability) or "").strip().lower()
        if not granted:
            return False
        if required_level == "read":
            return granted in {"read", "write", "admin"}
        if required_level == "write":
            return granted in {"write", "admin"}
        return granted == required_level

    def list_installation_repositories(
        self,
        db: Session,
        *,
        organization_id: int,
        installation_pk: int,
    ) -> list[dict[str, Any]]:
        """List repositories accessible to an organization's GitHub App installation."""
        inst = db.scalar(
            select(GitHubInstallation).where(
                GitHubInstallation.id == installation_pk,
                GitHubInstallation.organization_id == organization_id,
            )
        )
        if inst is None or inst.status == "deleted":
            raise LookupError("GitHub App installation not found for this organization.")

        token = self.get_installation_access_token(db, installation_pk=inst.id)
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(
                    f"{_GITHUB_API_BASE}/installation/repositories",
                    headers={
                        **_APP_HEADERS,
                        "Authorization": f"token {token}",
                    },
                    params={"per_page": 100},
                )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RuntimeError("Failed to list installation repositories from GitHub.") from exc

        connected_ids = set(
            db.scalars(
                select(Repository.github_repo_id).where(Repository.status != "disconnected")
            ).all()
        )
        repos = []
        for item in data.get("repositories") or []:
            gh_id = int(item["id"])
            repos.append({
                "github_repo_id": gh_id,
                "name": str(item["name"]),
                "full_name": str(item["full_name"]),
                "html_url": str(item["html_url"]),
                "private": bool(item.get("private", False)),
                "default_branch": item.get("default_branch"),
                "already_connected": gh_id in connected_ids,
            })
        return repos

    @staticmethod
    def verify_webhook_signature(raw_body: bytes, signature_header: str | None) -> bool:
        """Verify X-Hub-Signature-256 HMAC against GITHUB_WEBHOOK_SECRET."""
        secret = (settings.GITHUB_WEBHOOK_SECRET or "").strip()
        if not secret or not signature_header:
            return False
        if not signature_header.startswith("sha256="):
            return False
        expected = "sha256=" + hmac.new(
            secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(signature_header.strip(), expected)

    @staticmethod
    def record_webhook_delivery(delivery_id: str | None) -> bool:
        """Return True if delivery_id is new; False if duplicate replay."""
        if not delivery_id or not delivery_id.strip():
            return True
        client = None
        try:
            client = get_redis_client()
            key = f"codesentinel:gh_webhook_delivery:{delivery_id.strip()}"
            return bool(client.set(key, "1", ex=_WEBHOOK_DELIVERY_TTL_SECONDS, nx=True))
        except (RedisError, RuntimeError):
            return True
        finally:
            if client is not None:
                client.close()

    def process_webhook_event(
        self,
        db: Session,
        *,
        event: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Handle GitHub App lifecycle, repository sync, and PR review webhook events."""
        norm_event = (event or "").strip().lower()
        action = str(payload.get("action") or "").strip().lower()
        now = datetime.now(UTC)

        if norm_event == "installation":
            inst_obj = payload.get("installation") or {}
            gh_inst_id = inst_obj.get("id")
            if not gh_inst_id:
                return {"handled": False, "reason": "missing_installation_id"}
            inst = db.scalar(
                select(GitHubInstallation).where(
                    GitHubInstallation.installation_id == int(gh_inst_id)
                )
            )
            if inst is None:
                return {"handled": False, "reason": "unknown_installation"}

            status_map = {
                "deleted": "deleted",
                "suspend": "suspended",
                "unsuspend": "active",
            }
            new_status = status_map.get(action)
            if new_status is None:
                return {"handled": False, "reason": f"ignored_action:{action}"}

            inst.status = new_status
            inst.updated_at = now
            self._record_audit(
                db,
                actor_user_id=None,
                organization_id=inst.organization_id,
                repository_id=None,
                action=f"github_app.installation_{action}",
                target_type="github_installation",
                target_id=str(inst.id),
                metadata={"installation_id": inst.installation_id},
            )
            db.commit()
            self.invalidate_installation_tokens(installation_id=inst.installation_id)
            authorization_service.invalidate_org_permissions(db, organization_id=inst.organization_id)
            return {"handled": True, "status": new_status}

        if norm_event == "installation_repositories":
            inst_obj = payload.get("installation") or {}
            gh_inst_id = inst_obj.get("id")
            if not gh_inst_id:
                return {"handled": False, "reason": "missing_installation_id"}
            inst = db.scalar(
                select(GitHubInstallation).where(
                    GitHubInstallation.installation_id == int(gh_inst_id)
                )
            )
            if inst is None:
                return {"handled": False, "reason": "unknown_installation"}

            removed = payload.get("repositories_removed") or []
            removed_ids = [int(r["id"]) for r in removed if r.get("id") is not None]
            disconnected_count = 0
            if removed_ids:
                repos = list(
                    db.scalars(
                        select(Repository).where(
                            Repository.organization_id == inst.organization_id,
                            Repository.github_installation_id == inst.id,
                            Repository.github_repo_id.in_(removed_ids),
                            Repository.status != "disconnected",
                        )
                    ).all()
                )
                for repo in repos:
                    repo.status = "disconnected"
                    repo.updated_at = now
                    disconnected_count += 1
                    self._record_audit(
                        db,
                        actor_user_id=None,
                        organization_id=inst.organization_id,
                        repository_id=repo.id,
                        action="repo.revoked_by_github_app",
                        target_type="repository",
                        target_id=str(repo.id),
                        metadata={"github_repo_id": repo.github_repo_id},
                    )
                db.commit()
                for repo in repos:
                    authorization_service.invalidate_repo_permission(repository_id=repo.id)
                self.invalidate_installation_tokens(installation_id=inst.installation_id)

            return {"handled": True, "disconnected_repositories": disconnected_count}

        if norm_event == "repository":
            repo_obj = payload.get("repository") or {}
            gh_repo_id = repo_obj.get("id")
            if not gh_repo_id:
                return {"handled": False, "reason": "missing_repo_id"}
            repos = list(
                db.scalars(
                    select(Repository).where(
                        Repository.github_repo_id == int(gh_repo_id),
                        Repository.status != "disconnected",
                    )
                ).all()
            )
            if not repos:
                return {"handled": False, "reason": "unknown_repository"}

            for repo in repos:
                if action in {"renamed", "transferred"}:
                    new_full_name = str(repo_obj.get("full_name") or repo.full_name)
                    new_name = str(repo_obj.get("name") or repo.name)
                    new_html_url = str(repo_obj.get("html_url") or repo.html_url)
                    if action == "transferred" and repo.github_installation_id is not None:
                        inst = db.get(GitHubInstallation, repo.github_installation_id)
                        new_owner_login = str((repo_obj.get("owner") or {}).get("login") or "")
                        if (
                            inst is not None
                            and new_owner_login
                            and new_owner_login.lower() != inst.account_login.lower()
                        ):
                            repo.status = "disconnected"
                    repo.name = new_name
                    repo.full_name = new_full_name
                    repo.html_url = new_html_url
                    repo.updated_at = now
                elif action == "deleted":
                    repo.status = "disconnected"
                    repo.updated_at = now
                self._record_audit(
                    db,
                    actor_user_id=None,
                    organization_id=repo.organization_id,
                    repository_id=repo.id,
                    action=f"repo.webhook_{action}",
                    target_type="repository",
                    target_id=str(repo.id),
                    metadata={"full_name": repo.full_name, "status": repo.status},
                )
            db.commit()
            for repo in repos:
                authorization_service.invalidate_repo_permission(repository_id=repo.id)
            return {"handled": True, "updated_repositories": len(repos)}

        if norm_event == "pull_request" and action in {"opened", "synchronize", "reopened"}:
            repo_obj = payload.get("repository") or {}
            pr_obj = payload.get("pull_request") or {}
            gh_repo_id = repo_obj.get("id")
            pull_number = payload.get("number") or pr_obj.get("number")
            if not gh_repo_id or not pull_number:
                return {"handled": False, "reason": "missing_pr_metadata"}

            repo = db.scalar(
                select(Repository).where(
                    Repository.github_repo_id == int(gh_repo_id),
                    Repository.status == "active",
                )
            )
            if repo is None or repo.organization_id is None or repo.owner_user_id is None:
                return {"handled": False, "reason": "repository_not_connected"}
            if not bool((repo.settings or {}).get("auto_review_prs", False)):
                return {"handled": False, "reason": "auto_review_disabled"}

            org = db.get(Organization, repo.organization_id)
            if org is None or org.status != "active":
                return {"handled": False, "reason": "organization_inactive"}

            if repo.github_installation_id is not None:
                inst = db.get(GitHubInstallation, repo.github_installation_id)
                if inst is None or inst.status != "active":
                    return {"handled": False, "reason": "installation_inactive"}

            owner_slug, repo_slug = repo.full_name.split("/", 1)
            task_id = str(uuid4())
            dedup_key = f"pull_request_review:{repo.id}:pr:{int(pull_number)}"
            job, created = job_service.create_job(
                db=db,
                task_id=task_id,
                task_type="pull_request_review",
                user_id=repo.owner_user_id,
                repository_id=repo.id,
                dedup_key=dedup_key,
                payload={
                    "owner": owner_slug,
                    "repo_name": repo_slug,
                    "pull_number": int(pull_number),
                    "organization_id": repo.organization_id,
                    "repository_id": repo.id,
                    "trigger": f"webhook:{action}",
                },
            )
            # Persist organization_id on BackgroundJob
            if job.organization_id != repo.organization_id:
                job.organization_id = repo.organization_id
                db.commit()

            if created:
                from app.tasks.review_tasks import pull_request_review_task

                try:
                    pull_request_review_task.apply_async(
                        kwargs={
                            "owner": owner_slug,
                            "repo_name": repo_slug,
                            "pull_number": int(pull_number),
                            "user_id": repo.owner_user_id,
                            "organization_id": repo.organization_id,
                            "repository_id": repo.id,
                            "enable_multi_agent": True,
                        },
                        task_id=task_id,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Failed to enqueue webhook PR review job %s: %s", task_id, exc)
                    job_service.mark_failure(
                        db=db,
                        task_id=task_id,
                        error_message="Failed to enqueue webhook review task.",
                        stage="Initializing review",
                    )
            return {
                "handled": True,
                "job_id": job.task_id,
                "deduplicated": not created,
            }

        return {"handled": False, "reason": f"unhandled_event:{norm_event}"}


github_app_service = GitHubAppService()
