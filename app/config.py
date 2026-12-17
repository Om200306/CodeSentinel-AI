import hashlib
import secrets
from functools import cached_property

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    APP_NAME: str = "CodeSentinel AI"
    APP_ENV: str = "development"

    GITHUB_TOKEN: str = ""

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
    ALLOW_GITHUB_PAT_BEARER: bool = True
    MAX_REQUEST_BODY_BYTES: int = 5_242_880
    ALLOW_UNTRUSTED_REPO_ESLINT_CONFIG: bool = False
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_DEFAULT_PER_MINUTE: int = 120
    RATE_LIMIT_AUTH_PER_MINUTE: int = 30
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
    def bootstrap_admin_set(self) -> set[str]:
        return {
            name.strip().lower()
            for name in self.BOOTSTRAP_ADMIN_USERNAMES.split(",")
            if name.strip()
        }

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

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()
