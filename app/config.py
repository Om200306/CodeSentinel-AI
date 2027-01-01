import hashlib
import secrets
from functools import cached_property

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "CodeSentinel AI"
    APP_ENV: str = "development"

    GITHUB_TOKEN: str = ""
    ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK: bool = False

    # GitHub App Integration (Phase 8)
    GITHUB_APP_ID: str
    GITHUB_APP_SLUG: str 
    GITHUB_APP_PRIVATE_KEY: str
    GITHUB_APP_PRIVATE_KEY_PATH: str
    GITHUB_WEBHOOK_SECRET: str

    # Application Authentication & GitHub OAuth (Phase 14)
    JWT_SECRET_KEY: str = ""
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    GITHUB_OAUTH_CLIENT_ID: str
    GITHUB_OAUTH_CLIENT_SECRET: str
    GITHUB_OAUTH_REDIRECT_URI: str = "http://localhost:8000/auth/github/callback"
    GITHUB_OAUTH_SCOPES: str = "read:user user:email repo"
    GITHUB_TOKEN_ENCRYPTION_KEY: str = ""

    FRONTEND_URL: str = "http://localhost:5173"
    ALLOWED_REDIRECT_URIS: str = "http://localhost:5173,http://127.0.0.1:5173"
    AUTH_COOKIE_SECURE: bool = False
    AUTH_COOKIE_SAMESITE: str = "lax"
    ALLOW_GITHUB_PAT_BEARER: bool = False
    AUTH_REVOCATION_FAIL_CLOSED: bool = False
    MAX_REQUEST_BODY_BYTES: int = 5_242_880
    CSRF_PROTECTION_ENABLED: bool = True
    AUDIT_LOG_RETENTION_DAYS: int = 365
    PRIVATE_REPO_DATA_RETENTION_DAYS: int = 90
    ALLOW_UNTRUSTED_REPO_ESLINT_CONFIG: bool = False
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_DEFAULT_PER_MINUTE: int = 120
    RATE_LIMIT_AUTH_PER_MINUTE: int = 30
    RATE_LIMIT_ADMIN_AUTH_PER_MINUTE: int = 15
    RATE_LIMIT_ADMIN_VERIFY_PER_MINUTE: int = 10
    RATE_LIMIT_REVIEW_PER_MINUTE: int = 20
    RATE_LIMIT_FAIL_OPEN: bool = True
    TRUST_PROXY_HEADERS: bool = False
    REQUEST_TIMEOUT_SECONDS: float = 60.0
    READINESS_CHECK_WORKERS: bool = False
    LOG_LEVEL: str = "INFO"
    LOG_FORMAT: str = "json"
    METRICS_ENABLED: bool = True
    METRICS_AUTH_TOKEN: str = ""
    SENTRY_DSN: str = ""
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 1800
    DB_STATEMENT_TIMEOUT_MS: int = 30000
    CELERY_MAX_TASKS_PER_CHILD: int = 50
    JOB_STUCK_TIMEOUT_SECONDS: int = 900
    BOOTSTRAP_ADMIN_USERNAMES: str = ""
    BOOTSTRAP_SUPER_ADMIN_GITHUB_IDS: str = ""

    # Passwordless Admin Authentication (WebAuthn/FIDO2) & Centralized Approval
    ADMIN_VERIFICATION_EMAIL_ID: str = ""
    ADMIN_VERIFICATION_TOKEN_EXPIRY_MINUTES: int = 15
    ADMIN_APPROVER_REQUIRE_PASSKEY: bool = False
    ADMIN_STEP_UP_MAX_AGE_SECONDS: int = 300
    ADMIN_MAX_PASSKEYS_PER_USER: int = 10
    WEBAUTHN_RP_ID: str = "localhost"
    WEBAUTHN_RP_NAME: str = "CodeSentinel AI"
    WEBAUTHN_ALLOWED_ORIGINS: str = "http://localhost:5173"
    WEBAUTHN_CHALLENGE_EXPIRY_SECONDS: int = 300
    FRONTEND_BASE_URL: str = ""

    # Invitations & Email Delivery (Phase 7)
    INVITATION_EXPIRE_DAYS: int = 7
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = "noreply@codesentinel.local"
    SMTP_USE_TLS: bool = True

    LLM_PROVIDER: str = "ollama"

    LLM_MODEL: str = ""

    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = ""

    LLM_FALLBACK_ENABLED: bool = True
    LLM_FALLBACK_PROVIDERS: str = "gemini,ollama"
    LLM_PRIVATE_REPO_ALLOWED_PROVIDERS: str = "groq,ollama"

    GROQ_MODEL: str | None = None
    GROQ_API_KEY: str = ""
    GROQ_TPM_LIMIT: int = 8000
    GROQ_TPM_SAFETY_RATIO: float = 0.875
    GROQ_RPM_LIMIT: int = 30
    GROQ_INCLUDE_REASONING: bool = False
    GROQ_REASONING_EFFORT: str | None = "low"
    GROQ_VALIDATE_MODELS: bool = True
    GROQ_MODEL_VALIDATION_TTL_SECONDS: int = 300
    GROQ_DISABLED_MODELS: str = "qwen/qwen3-32b"

    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta"
    GEMINI_TPM_LIMIT: int = 250000
    GEMINI_RPM_LIMIT: int = 15

    OLLAMA_ENABLED: bool = False
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen3:1.7b"

    OPENAI_MODEL: str = "gpt-4o-mini"

    # Optional per-agent overrides; empty defaults ensure all nodes use LLM_MODEL
    SECURITY_AGENT_MODEL: str = ""
    BUG_DETECTION_AGENT_MODEL: str = ""
    PERFORMANCE_AGENT_MODEL: str = ""
    ARCHITECTURE_AGENT_MODEL: str = ""
    TEST_GENERATOR_AGENT_MODEL: str = ""
    REPORT_GENERATOR_AGENT_MODEL: str = ""
    GENERAL_REVIEW_AGENT_MODEL: str = ""

    # Optional JSON override mapping model_id -> {tpm_limit, rpm_limit, tpd_limit, rpd_limit, max_input_tokens, max_output_tokens, max_concurrency, timeout_seconds, quota_group}
    LLM_MODEL_LIMITS_JSON: str = ""

    # Rate limiting & concurrency
    LLM_RATE_LIMIT_ENABLED: bool = True
    LLM_RATE_LIMIT_BACKEND: str = "redis"
    LLM_TPM_LIMIT: int = 8000
    LLM_RPM_LIMIT: int = 30
    LLM_MAX_INPUT_TOKENS: int = 0
    LLM_MAX_OUTPUT_TOKENS: int = 0
    LLM_OUTPUT_TOKEN_RESERVE: int = 0
    LLM_CHUNK_OVERLAP_LINES: int = 10
    LLM_MAX_CONCURRENT_REQUESTS: int = 4
    LLM_PROVIDER_MAX_CONCURRENT_REQUESTS: int = 4
    LLM_MODEL_MAX_CONCURRENT_REQUESTS: int = 2
    LLM_MAX_WAIT_SECONDS: float = 120.0
    LLM_RATE_LIMIT_FALLBACK_WAIT_THRESHOLD_SECONDS: float = 8.0

    # Retry & timeout configuration
    LLM_MAX_RETRIES: int = 4
    LLM_MAX_TOTAL_ATTEMPTS: int = 8
    LLM_RETRY_BASE_DELAY_SECONDS: float = 2.0
    LLM_RETRY_MAX_DELAY_SECONDS: float = 60.0
    LLM_REQUEST_TIMEOUT_SECONDS: float = 120.0
    LLM_BATCH_DELAY_SECONDS: float = 0.0

    # Circuit breaker
    LLM_CIRCUIT_BREAKER_ENABLED: bool = True
    LLM_CIRCUIT_BREAKER_THRESHOLD: int = 5
    LLM_CIRCUIT_BREAKER_RESET_SECONDS: int = 60

    # Multi-agent orchestration
    MULTI_AGENT_EXECUTION_MODE: str = "parallel"
    REQUIRED_SPECIALIST_AGENTS: str = "SecurityAgent,BugDetectionAgent"

    # Observability & token tracking
    LLM_TOKEN_TRACKING_ENABLED: bool = True
    LLM_LOG_RAW_PREVIEW_CHARS: int = 500

    DATABASE_URL: str

    REDIS_URL: str = "redis://localhost:6379/0"

    CELERY_BROKER_URL: str | None = None
    CELERY_RESULT_BACKEND: str | None = None
    CELERY_WORKER_CONCURRENCY: int = 2
    CELERY_TASK_SOFT_TIME_LIMIT: int = 300
    CELERY_TASK_TIME_LIMIT: int = 360
    CELERY_RESULT_EXPIRES: int = 3600
    CELERY_LOG_LEVEL: str = "INFO"

    SANDBOX_WORK_DIR: str | None = None

    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"

    OPENAI_API_KEY: str | None = None
    VECTOR_STORE_PROVIDER: str = "postgres"
    EMBEDDING_PROVIDER: str = "auto"
    EMBEDDING_MODEL: str = ""
    EMBEDDING_API_KEY: str = ""
    EMBEDDING_REQUEST_TIMEOUT_SECONDS: float = 30.0
    EMBEDDING_BATCH_SIZE: int = 16
    RAG_ENABLED: bool = True
    RAG_INDEXING_TIMEOUT_SECONDS: float = 60.0
    RAG_TOP_K: int = 8
    TEST_GENERATION_ENABLED: bool = True
    TEST_GEN_MAX_FILES: int = 6
    TEST_GEN_MAX_BATCHES: int = 4
    GROQ_MODEL_CACHE_TTL_SECONDS: int = 300

    @property
    def is_production(self) -> bool:
        return self.APP_ENV.strip().lower() == "production"

    @cached_property
    def _ephemeral_dev_secret(self) -> str:
        # Generated per-process only in non-production when JWT_SECRET_KEY is unset.
        return secrets.token_urlsafe(48)

    @property
    def effective_jwt_secret(self) -> str:
        secret = self.JWT_SECRET_KEY.strip()
        if secret:
            if self.is_production and len(secret) < 32:
                raise RuntimeError(
                    "JWT_SECRET_KEY must be at least 32 characters in production."
                )
            return secret
        if self.is_production:
            raise RuntimeError("JWT_SECRET_KEY must be configured in production.")
        return self._ephemeral_dev_secret

    @property
    def effective_encryption_key_seed(self) -> bytes:
        raw = self.GITHUB_TOKEN_ENCRYPTION_KEY.strip()
        if not raw:
            if self.is_production:
                raise RuntimeError(
                    "GITHUB_TOKEN_ENCRYPTION_KEY must be configured in production."
                )
            raw = self.effective_jwt_secret
        return hashlib.sha256(raw.encode("utf-8")).digest()

    @property
    def effective_frontend_base_url(self) -> str:
        raw = (self.FRONTEND_BASE_URL or self.FRONTEND_URL or "http://localhost:5173").strip()
        return raw.rstrip("/")

    @property
    def effective_admin_verification_email(self) -> str:
        """Return strictly validated ADMIN_VERIFICATION_EMAIL_ID or fail securely."""
        from email_validator import EmailNotValidError, validate_email

        raw = (self.ADMIN_VERIFICATION_EMAIL_ID or "").strip()
        if not raw:
            raise RuntimeError(
                "ADMIN_VERIFICATION_EMAIL_ID is not configured. "
                "Admin account enrollment and passkey verification cannot proceed."
            )
        try:
            parsed = validate_email(raw, check_deliverability=False)
        except EmailNotValidError as exc:
            raise RuntimeError(
                "ADMIN_VERIFICATION_EMAIL_ID is invalid. "
                "Configure a valid email address before proceeding."
            ) from exc
        return parsed.normalized

    @property
    def webauthn_allowed_origins_list(self) -> list[str]:
        origins = [
            origin.strip().rstrip("/")
            for origin in self.WEBAUTHN_ALLOWED_ORIGINS.split(",")
            if origin.strip()
        ]
        if not origins:
            fallback = self.effective_frontend_base_url
            if fallback:
                origins.append(fallback)
        return origins

    @property
    def allowed_redirect_origins(self) -> list[str]:
        origins = [
            origin.strip().rstrip("/")
            for origin in self.ALLOWED_REDIRECT_URIS.split(",")
            if origin.strip()
        ]
        frontend = self.FRONTEND_URL.strip().rstrip("/")
        if frontend and frontend not in origins:
            origins.append(frontend)
        return origins

    @property
    def effective_revocation_fail_closed(self) -> bool:
        return bool(self.AUTH_REVOCATION_FAIL_CLOSED or self.is_production)

    @property
    def bootstrap_admin_set(self) -> set[str]:
        return {
            name.strip().lower()
            for name in self.BOOTSTRAP_ADMIN_USERNAMES.split(",")
            if name.strip()
        }

    @property
    def bootstrap_super_admin_github_ids_set(self) -> set[int]:
        ids: set[int] = set()
        for raw in self.BOOTSTRAP_SUPER_ADMIN_GITHUB_IDS.split(","):
            cleaned = raw.strip()
            if cleaned.isdigit():
                ids.add(int(cleaned))
        return ids

    def is_bootstrap_super_admin(self, *, github_user_id: int, username: str) -> bool:
        """Determine if an authenticating GitHub identity should be bootstrapped as Super Admin."""
        if github_user_id in self.bootstrap_super_admin_github_ids_set:
            return True
        # Username-based bootstrap is restricted to non-production to prevent handle-rename attacks.
        return bool(not self.is_production and username.strip().lower() in self.bootstrap_admin_set)

    def resolve_llm_api_key(self, provider_name: str) -> str:
        """Resolve API key for a provider, preferring unified LLM_API_KEY for LLM_PROVIDER."""
        norm = (provider_name or "").strip().lower()
        primary = (self.LLM_PROVIDER or "").strip().lower()
        unified = (self.LLM_API_KEY or "").strip()
        if unified and norm == primary:
            return unified
        if norm == "groq":
            return (self.GROQ_API_KEY or "").strip()
        if norm == "gemini":
            return (self.GEMINI_API_KEY or "").strip()
        if norm == "openai":
            return (self.OPENAI_API_KEY or "").strip()
        return ""

    def resolve_embedding_api_key(self, provider_name: str) -> str:
        """Resolve API key for embedding provider, falling back to LLM_API_KEY when same provider."""
        norm = (provider_name or "").strip().lower()
        explicit = (self.EMBEDDING_API_KEY or "").strip()
        if explicit:
            return explicit
        primary = (self.LLM_PROVIDER or "").strip().lower()
        if norm == primary and (self.LLM_API_KEY or "").strip():
            return self.LLM_API_KEY.strip()
        if norm == "openai":
            return (self.OPENAI_API_KEY or "").strip()
        if norm == "gemini":
            return (self.GEMINI_API_KEY or "").strip()
        return ""

    @property
    def effective_groq_model(self) -> str:
        if (
            (self.LLM_PROVIDER or "").strip().lower() == "groq"
            and self.LLM_MODEL
            and self.LLM_MODEL.strip()
            and ":" not in self.LLM_MODEL
        ):
            return self.LLM_MODEL.strip()
        if self.GROQ_MODEL and self.GROQ_MODEL.strip():
            return self.GROQ_MODEL.strip()
        if self.LLM_MODEL and self.LLM_MODEL.strip() and ":" not in self.LLM_MODEL:
            return self.LLM_MODEL.strip()
        return "openai/gpt-oss-20b"

    @property
    def effective_celery_broker_url(self) -> str:
        return self.CELERY_BROKER_URL or self.REDIS_URL

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def effective_celery_result_backend(self) -> str:
        return self.CELERY_RESULT_BACKEND or self.REDIS_URL

    @property
    def fallback_providers_list(self) -> list[str]:
        return [
            item.strip().lower()
            for item in self.LLM_FALLBACK_PROVIDERS.split(",")
            if item.strip()
        ]

    @property
    def groq_disabled_models_set(self) -> set[str]:
        return {
            item.strip().lower()
            for item in self.GROQ_DISABLED_MODELS.split(",")
            if item.strip()
        }

    @property
    def required_specialist_agents_set(self) -> set[str]:
        return {
            item.strip()
            for item in self.REQUIRED_SPECIALIST_AGENTS.split(",")
            if item.strip()
        }

    @property
    def private_repo_allowed_providers_set(self) -> set[str]:
        return {
            item.strip().lower()
            for item in self.LLM_PRIVATE_REPO_ALLOWED_PROVIDERS.split(",")
            if item.strip()
        }

    def evaluate_production_security(self) -> dict[str, object]:
        """Evaluate non-secret security posture checks before onboarding external users."""
        jwt_ok = len((self.JWT_SECRET_KEY or "").strip()) >= 32
        enc_ok = len((self.GITHUB_TOKEN_ENCRYPTION_KEY or "").strip()) >= 32
        cookie_secure_ok = bool(self.AUTH_COOKIE_SECURE or self.is_production)
        pat_disabled = not bool(self.ALLOW_GITHUB_PAT_BEARER)
        global_fallback_disabled = not bool(self.ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK)
        rate_limit_ok = bool(self.RATE_LIMIT_ENABLED)
        csrf_ok = bool(self.CSRF_PROTECTION_ENABLED)
        cors_origins = self.cors_origins_list
        cors_ok = bool(cors_origins) and "*" not in cors_origins
        webhook_ok = not bool((self.GITHUB_APP_ID or "").strip()) or bool(
            (self.GITHUB_WEBHOOK_SECRET or "").strip()
        )
        bootstrap_id_ok = (not self.is_production) or bool(
            self.bootstrap_super_admin_github_ids_set
        )
        try:
            _ = self.effective_admin_verification_email
            admin_verify_email_ok = True
        except RuntimeError:
            admin_verify_email_ok = False
        webauthn_origins = self.webauthn_allowed_origins_list
        webauthn_ok = bool((self.WEBAUTHN_RP_ID or "").strip()) and bool(webauthn_origins) and (
            not self.is_production
            or (
                self.WEBAUTHN_RP_ID.strip().lower() not in {"localhost", "127.0.0.1"}
                and all(o.startswith("https://") for o in webauthn_origins)
            )
        )
        retention_ok = (
            int(self.AUDIT_LOG_RETENTION_DAYS) >= 30
            and int(self.PRIVATE_REPO_DATA_RETENTION_DAYS) >= 1
        )

        checks = [
            {
                "id": "jwt_secret_strength",
                "label": "Strong JWT signing secret (>= 32 chars)",
                "status": "pass" if jwt_ok else "fail",
                "severity": "critical",
                "detail": "JWT_SECRET_KEY meets minimum entropy length."
                if jwt_ok
                else "Set JWT_SECRET_KEY to at least 32 random characters.",
            },
            {
                "id": "github_token_encryption_key",
                "label": "Dedicated GitHub token encryption key (>= 32 chars)",
                "status": "pass" if enc_ok else "fail",
                "severity": "critical",
                "detail": "GITHUB_TOKEN_ENCRYPTION_KEY is configured."
                if enc_ok
                else "Set GITHUB_TOKEN_ENCRYPTION_KEY to at least 32 random characters.",
            },
            {
                "id": "secure_auth_cookies",
                "label": "Secure HttpOnly auth cookies",
                "status": "pass" if cookie_secure_ok else "warn",
                "severity": "high",
                "detail": "Secure cookie flag is enforced."
                if cookie_secure_ok
                else "Enable AUTH_COOKIE_SECURE=true in HTTPS deployments.",
            },
            {
                "id": "pat_bearer_disabled",
                "label": "Legacy PAT bearer login disabled",
                "status": "pass" if pat_disabled else ("fail" if self.is_production else "warn"),
                "severity": "high",
                "detail": "Bearer authentication accepts signed session JWTs only."
                if pat_disabled
                else "Disable ALLOW_GITHUB_PAT_BEARER=false before production onboarding.",
            },
            {
                "id": "global_token_fallback_disabled",
                "label": "Global GITHUB_TOKEN fallback disabled",
                "status": "pass" if global_fallback_disabled else "fail",
                "severity": "critical",
                "detail": "Tenant/installation-scoped GitHub credentials only."
                if global_fallback_disabled
                else "Disable ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK=false to preserve tenant isolation.",
            },
            {
                "id": "csrf_origin_protection",
                "label": "CSRF Origin/Referer protection enabled",
                "status": "pass" if csrf_ok else "fail",
                "severity": "high",
                "detail": "Cookie-authenticated state changes verify trusted origins."
                if csrf_ok
                else "Enable CSRF_PROTECTION_ENABLED=true.",
            },
            {
                "id": "rate_limiting_enabled",
                "label": "Distributed API rate limiting enabled",
                "status": "pass" if rate_limit_ok else "fail",
                "severity": "high",
                "detail": "Rate limiting active across auth, review, and standard endpoints."
                if rate_limit_ok
                else "Enable RATE_LIMIT_ENABLED=true.",
            },
            {
                "id": "cors_origin_restriction",
                "label": "Explicit non-wildcard CORS origins",
                "status": "pass" if cors_ok else "fail",
                "severity": "high",
                "detail": f"{len(cors_origins)} explicit origin(s) allowed."
                if cors_ok
                else "Remove wildcard '*' and configure explicit CORS_ORIGINS.",
            },
            {
                "id": "github_webhook_signature",
                "label": "GitHub App webhook HMAC secret configured",
                "status": "pass" if webhook_ok else "fail",
                "severity": "high",
                "detail": "Webhook signature verification is configured."
                if webhook_ok
                else "Set GITHUB_WEBHOOK_SECRET when GITHUB_APP_ID is configured.",
            },
            {
                "id": "super_admin_id_bootstrap",
                "label": "Immutable GitHub user ID Super Admin bootstrap",
                "status": "pass" if bootstrap_id_ok else "warn",
                "severity": "medium",
                "detail": "Bootstrap Super Admin relies on immutable GitHub numeric IDs."
                if bootstrap_id_ok
                else "Configure BOOTSTRAP_SUPER_ADMIN_GITHUB_IDS for production.",
            },
            {
                "id": "admin_verification_email",
                "label": "Centralized Admin verification email configured",
                "status": "pass" if admin_verify_email_ok else ("fail" if self.is_production else "warn"),
                "severity": "critical",
                "detail": "ADMIN_VERIFICATION_EMAIL_ID is configured and validated."
                if admin_verify_email_ok
                else "Set ADMIN_VERIFICATION_EMAIL_ID to a dedicated security mailbox.",
            },
            {
                "id": "webauthn_rp_configuration",
                "label": "WebAuthn RP ID and HTTPS origins configured",
                "status": "pass" if webauthn_ok else ("fail" if self.is_production else "warn"),
                "severity": "high",
                "detail": f"RP ID '{self.WEBAUTHN_RP_ID}' with {len(webauthn_origins)} allowed origin(s)."
                if webauthn_ok
                else "Configure non-localhost WEBAUTHN_RP_ID and https:// WEBAUTHN_ALLOWED_ORIGINS.",
            },
            {
                "id": "retention_policies",
                "label": "Audit log & private repo data retention policy",
                "status": "pass" if retention_ok else "warn",
                "severity": "medium",
                "detail": (
                    f"Audit logs retained {self.AUDIT_LOG_RETENTION_DAYS}d; "
                    f"private repo data {self.PRIVATE_REPO_DATA_RETENTION_DAYS}d."
                ),
            },
        ]
        failed = sum(1 for item in checks if item["status"] == "fail")
        return {
            "environment": self.APP_ENV,
            "ready_for_external_users": failed == 0,
            "audit_log_retention_days": int(self.AUDIT_LOG_RETENTION_DAYS),
            "private_repo_data_retention_days": int(self.PRIVATE_REPO_DATA_RETENTION_DAYS),
            "checks": checks,
        }

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()
