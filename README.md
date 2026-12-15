# CodeSentinel AI

**CodeSentinel AI** is a full-stack AI code review, static analysis, test-generation, and repository intelligence platform built with **FastAPI**, **LangGraph**, **Celery**, **PostgreSQL**, **Redis**, **Docker**, and **React + TypeScript**.

It combines deterministic static analyzers, multi-agent LLM code reviews, cross-file AST/RAG intelligence, isolated Docker test execution, and human-in-the-loop GitHub pull request publishing behind role-based access control and multi-tenant isolation.

---

## Key Capabilities

- **Multi-Language Static Analysis:** Ruff & Bandit (Python), ESLint 10 Flat Config (JavaScript/TypeScript), and Semgrep (Java, Go, PHP, Rust, Ruby, C, C++, C#, Kotlin).
- **LangGraph Review Workflows:**
  - Standard review pipeline (static analysis, AI code review, unit test generation, Docker sandbox execution, report generation).
  - Phase 13 multi-agent pipeline (`SecurityAgent`, `BugDetectionAgent`, `PerformanceAgent`, `ArchitectureAgent`, and `Coordinator` conflict resolution & prioritized remediation).
- **Repository Intelligence & Review Memory:**
  - AST-based dependency graph & cross-file bug/security taint detection.
  - Commit-isolated RAG semantic search stored in PostgreSQL (`code_chunks`).
  - Persistent per-repository `ReviewMemory` tracking recurring, dismissed, accepted, and addressed findings across commits.
- **GitHub PR Integration & Human Approval:** Fetches PR diffs, generates inline draft comments, verifies head SHA & diff lines, and publishes reviews to GitHub only after explicit human approval.
- **Isolated Docker Test Sandbox:** Runs generated `pytest` suites inside hardened, non-root, `--network none`, `--read-only` containers via `docker-socket-proxy`.
- **Asynchronous Job Processing:** Celery + Redis background jobs with PostgreSQL persistence, active-job deduplication, separated queues (`reviews`, `sandbox`, `health`), dead-letter tracking, and stuck-job recovery.
- **React Dashboard:** 9-page TypeScript + Tailwind CSS UI for repository registration, PR inspection, job polling, review reports, intelligence/memory management, and history analytics.

---

## Technology Stack

| Layer | Technologies |
|---|---|
| **Backend API** | Python 3.12, FastAPI, Pydantic v2, Uvicorn |
| **AI & Agents** | LangGraph, LangChain (`langchain-groq`, `langchain-ollama`, `langchain-openai`) |
| **Static Analysis** | Ruff, Bandit, ESLint 10, Semgrep |
| **Database & Migrations** | PostgreSQL 17, SQLAlchemy 2.1, Alembic |
| **Background Queue & Cache** | Celery 5.7, Redis 7 |
| **Test Sandbox** | Docker (`docker/Dockerfile.sandbox`), `tecnativa/docker-socket-proxy` |
| **Frontend** | React 18, TypeScript, Vite, Tailwind CSS, Axios, Recharts |

---

## Project Structure

```text
.
├── app/
│   ├── agents/             # LangGraph workflows, LLM wrapper, token budgeting, specialist nodes
│   ├── api/
│   │   ├── dependencies.py # JWT/PAT authentication, RBAC guards, user-scoped GitHub tokens
│   │   └── routes/         # auth, admin, github, review, history, jobs, memory, intelligence, health, metrics
│   ├── core/               # security middleware, rate limiter, structured logging, Prometheus metrics, error handling
│   ├── database/           # SQLAlchemy engine pooling, session management, connectivity check
│   ├── models/             # User, AuthSession, Repository, PullRequest, Review, Finding, BackgroundJob, CodeChunk, ReviewMemory
│   ├── schemas/            # Pydantic request/response schemas and input validators
│   ├── services/           # GitHub, auth, analyzers, RAG, cross-file analysis, review memory, job service, Docker test runner
│   ├── tasks/              # Celery tasks (review_tasks, test_tasks, health_tasks)
│   ├── celery_app.py       # Celery app, queue routing, retry & DLQ signals
│   ├── config.py           # Environment-driven Pydantic settings
│   └── main.py             # FastAPI app, middleware stack, /api/v1 & root routers
├── docker/
│   ├── Dockerfile.sandbox  # Non-root pytest execution image
│   └── Dockerfile.worker   # Non-root Celery worker image
├── frontend/               # React + TypeScript + Vite dashboard
├── migrations/             # Alembic migration scripts (7 revisions up to 7a3c5e9b1d40)
├── scripts/                # Operational scripts (backup_db.sh, restore_db.sh, migrate_safe.sh)
├── tests/                  # Pytest unit, security, reliability, and integration tests
├── docker-compose.yml      # PostgreSQL, Redis, docker-proxy, and celery-worker services
├── requirements-app.txt    # Runtime Python dependencies
└── requirements.txt        # Runtime + dev/test Python dependencies
```

---

## Security, Authentication & RBAC

- **Authentication:**
  - GitHub OAuth 2.0 (`/auth/github/login`, `/auth/github/callback`, `/auth/github/exchange`) with HMAC-signed expiring `state`, Redis single-use nonce tracking, and strict `ALLOWED_REDIRECT_URIS` validation.
  - Short-lived CodeSentinel JWT access tokens + rotating SHA-256-hashed refresh sessions (`auth_sessions`) + `HttpOnly`/`SameSite` cookies + `/auth/logout` revocation.
  - GitHub OAuth/PAT tokens are encrypted at rest in PostgreSQL using Fernet (`GITHUB_TOKEN_ENCRYPTION_KEY`) and never exposed to the frontend or logs.
- **Role-Based Access Control (RBAC):**
  - `viewer`: Read-only access to own dashboard, repositories, pull requests, review history, jobs, memory, and architecture/search.
  - `developer`: All viewer permissions plus registering repositories, running static/AI/multi-agent reviews, submitting background jobs, editing memory, and publishing approved PR reviews.
  - `admin`: All developer permissions plus user role/status management (`/admin/users*`) and background job health/recovery (`/admin/jobs/*`).
- **Application Hardening:**
  - Tenant isolation across PostgreSQL records, RAG `code_chunks`, agent tools, and per-user GitHub token scoping (`github_token_scope`).
  - Request body size limit (`MAX_REQUEST_BODY_BYTES`, default 5 MiB), HTTP security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cache-Control: no-store` on `/auth` & `/admin`), tightened CORS methods/headers, path-traversal/GitHub-slug input validators, secret-redacting log filters, prompt-injection delimiters, and disabled untrusted in-memory `eslint.config.*` execution by default.
  - Distributed Redis-backed tiered rate limiting (`RATE_LIMIT_AUTH_PER_MINUTE`, `RATE_LIMIT_REVIEW_PER_MINUTE`, `RATE_LIMIT_DEFAULT_PER_MINUTE`) and per-request timeouts (`REQUEST_TIMEOUT_SECONDS`).

---

## Observability & Endpoints

- **Health & Readiness:**
  - `GET /health` — Liveness probe (service name, version, environment, UTC timestamp).
  - `GET /ready` — Readiness probe checking PostgreSQL (`SELECT 1`), Redis (`PING`), and optional Celery workers (`READINESS_CHECK_WORKERS=true`). Returns `503` if dependencies are down.
- **Prometheus Metrics:**
  - `GET /metrics` — Exposes HTTP request/error/latency histograms, Celery task durations/failures, per-queue & DLQ lengths, review duration, LLM latency/tokens/estimated cost, and dependency health gauges (optionally protected by `METRICS_AUTH_TOKEN`).
- **Structured Logging:**
  - Configurable JSON or text logs (`LOG_FORMAT=json`, `LOG_LEVEL=INFO`) enriched with `request_id`, `user_id`, `job_id`, and `review_id` correlation IDs and automatic secret scrubbing.

### API Route Groups

All feature routes are served under `/api/v1/*` (and mirrored at root paths for backward compatibility):

| Prefix | Purpose |
|---|---|
| `/auth` | GitHub OAuth login/callback/exchange, token refresh, logout, `/auth/me` |
| `/admin` | Admin user role/status management, Celery job health & stuck-job reaper |
| `/github` | GitHub connection, repo/branch/file inspection, PR listing, PR review & publish |
| `/review` | Synchronous `/analyze`, `/agent`, and `/multi-agent` review endpoints |
| `/history` | Dashboard summary, repository registration, paginated PRs & review details |
| `/jobs` | Async repository & PR review job submission, status polling, and results |
| `/memory` | Per-repository `ReviewMemory` listing, settings toggle, status updates, clearing |
| `/intelligence` | Repository context/architecture, semantic RAG search, cross-file analysis |

---

## Local Development Setup

### 1. Prerequisites

- Python 3.12+
- Node.js 20+ & npm
- Docker & Docker Compose (for PostgreSQL, Redis, Celery worker, and sandbox image)
- Optional: Ollama (for local LLMs) or Groq / OpenAI API key

### 2. Configure Environment Variables

Copy the example environment file and replace placeholders with your local values (never commit `.env`):

```bash
cp .env.example .env
```

Key variables in `.env.example`:
- **Auth & OAuth:** `JWT_SECRET_KEY`, `GITHUB_TOKEN_ENCRYPTION_KEY`, `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET`, `GITHUB_OAUTH_REDIRECT_URI`, `FRONTEND_URL`, `ALLOWED_REDIRECT_URIS`, `BOOTSTRAP_ADMIN_USERNAMES`
- **LLM & Routing:** `LLM_PROVIDER` (`groq`, `gemini`, `ollama`, `openai`), `LLM_FALLBACK_ENABLED`, `LLM_FALLBACK_PROVIDERS`, `GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_TPM_LIMIT`, `GROQ_TPM_SAFETY_RATIO`, `GEMINI_API_KEY`, `GEMINI_MODEL`, `OLLAMA_ENABLED`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `SECURITY_AGENT_MODEL`, `BUG_DETECTION_AGENT_MODEL`, `PERFORMANCE_AGENT_MODEL`, `ARCHITECTURE_AGENT_MODEL`, `TEST_GENERATOR_AGENT_MODEL`, `LLM_RATE_LIMIT_ENABLED`, `LLM_RATE_LIMIT_BACKEND`, `LLM_CIRCUIT_BREAKER_ENABLED`, `GROQ_DISABLED_MODELS`, `GROQ_VALIDATE_MODELS`, `MULTI_AGENT_EXECUTION_MODE`
- **Embeddings:** `EMBEDDING_PROVIDER` (`ollama`), `EMBEDDING_MODEL` (`nomic-embed-text:latest`), `VECTOR_STORE_PROVIDER`, `EMBEDDING_BATCH_SIZE`, `EMBEDDING_REQUEST_TIMEOUT_SECONDS`, `RAG_ENABLED`, `RAG_INDEXING_TIMEOUT_SECONDS`
- **Data Stores:** `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `DATABASE_URL`, `REDIS_URL`
- **Rate Limits & Reliability:** `RATE_LIMIT_ENABLED`, `REQUEST_TIMEOUT_SECONDS`, `MAX_REQUEST_BODY_BYTES`, `JOB_STUCK_TIMEOUT_SECONDS`
- **Observability:** `LOG_LEVEL`, `LOG_FORMAT`, `METRICS_ENABLED`, `METRICS_AUTH_TOKEN`, `SENTRY_DSN`

### 3. Install Dependencies

Backend:
```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
```

Frontend:
```bash
cd frontend
npm install
cd ..
```

### 4. Start Infrastructure & Build Sandbox Image

Build the Phase 9 Python test sandbox image:
```bash
docker build -t codesentinel-python-sandbox:1.0 -f docker/Dockerfile.sandbox .
```

Start PostgreSQL, Redis, Docker Socket Proxy, and Celery Worker:
```bash
docker compose up -d --build
```

Run database migrations safely:
```bash
./scripts/migrate_safe.sh
```

### 5. Run Backend API & Frontend Dashboard

Start FastAPI:
```bash
./venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Start Celery worker locally (if not using the Compose worker container):
```bash
./venv/bin/celery -A app.celery_app:celery_app worker -Q reviews,sandbox,health,celery --loglevel=INFO
```

Start React frontend:
```bash
cd frontend
npm run dev
```

- Frontend UI: `http://localhost:5173`
- Backend API & OpenAPI docs: `http://localhost:8000/docs`

---

## Database Operations

- **Safe Migrations:**
  ```bash
  DRY_RUN=true ./scripts/migrate_safe.sh   # Preview SQL without applying
  ./scripts/migrate_safe.sh                # Verify single head & upgrade to head
  ```
- **Backup (compressed `pg_dump` + SHA-256 + retention pruning):**
  ```bash
  POSTGRES_COMPOSE_SERVICE=postgres ./scripts/backup_db.sh
  ```
- **Reset DB Data & Upgrade All Migrations (refuses in `APP_ENV=production` unless overridden):**
  ```bash
  ./venv/bin/python scripts/reset_db.py --yes              # Full schema reset + alembic upgrade head
  ./venv/bin/python scripts/reset_db.py --data-only --yes  # Truncate all tables + alembic upgrade head
  ```
- **Restore (verifies SHA-256 checksum and restores in a single transaction):**
  ```bash
  POSTGRES_COMPOSE_SERVICE=postgres ./scripts/restore_db.sh ./backups/postgres/<file>.dump
  ```

---

## Testing & Verification

### Backend

Run offline unit/API/security/reliability tests (when PostgreSQL/Redis/Docker are not running):
```bash
./venv/bin/pytest -q --ignore=tests/test_database_connection.py --ignore=tests/test_redis_connection.py -k "not test_postgres_tables_match_metadata_when_migrated and not test_runner_executes_generated_test"
```

Run full backend suite (requires running PostgreSQL, Redis, and Docker sandbox image):
```bash
./venv/bin/pytest -v
```

Lint & static security scan:
```bash
./venv/bin/ruff check app tests
./venv/bin/bandit -r app/ -q
```

### Frontend

```bash
cd frontend
npm run typecheck
npm test
npm run build
```

---

## Production Readiness Roadmap (Phase 14 Status)

- [x] **Step 1:** Application authentication (GitHub OAuth, JWT + rotating refresh sessions, logout) & RBAC + multi-tenant isolation
- [x] **Step 2:** Application security hardening (`.gitignore`, clean `requirements.txt`, CORS, security headers, size limits, secret-safe logging, ESLint config guard, prompt boundaries)
- [x] **Step 3:** API reliability (`/health`, `/ready`, distributed Redis rate limiting, unified error envelopes, timeouts, `/api/v1`)
- [x] **Step 4:** Observability & monitoring (structured JSON logging with correlation IDs, Prometheus `/metrics`, LLM/Celery metrics)
- [x] **Step 5:** Database & background job reliability (pool tuning, composite indexes, backup/restore/migration scripts, queue routing, idempotency, DLQ, stuck-job reaper)
- [ ] **Step 6:** Production Docker architecture (multi-stage API & frontend Dockerfiles, `docker-compose.prod.yml`)
- [ ] **Step 7:** Production React frontend (OAuth login flow, protected routes, 401 session handling, `ErrorBoundary`)
- [ ] **Step 8:** CI/CD GitHub Actions pipelines, cloud deployment architecture & operations guides
