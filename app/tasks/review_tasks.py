import logging
import time
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from github.GithubException import GithubException
from sqlalchemy import func, select

try:
    from redis.exceptions import RedisError
except ImportError:  # pragma: no cover - fallback when redis package is absent

    class RedisError(Exception):
        pass

from app.agents.graph import run_review_workflow
from app.celery_app import celery_app
from app.config import settings
from app.core.logging import log_context, set_log_context
from app.core.metrics import metrics_registry
from app.database.session import SessionLocal
from app.models import GitHubInstallation, Repository, User
from app.services.auth_service import auth_service
from app.services.authorization_service import PERM_REVIEW_RUN, authorization_service
from app.services.github_app_service import github_app_service
from app.services.github_service import github_services, github_token_scope
from app.services.job_service import (
    STAGE_PROGRESS_MAP,
    TERMINAL_JOB_STATUSES,
    job_service,
)
from app.services.llm.exceptions import is_fatal_cancellation_error
from app.services.llm.manager import job_deadline_scope
from app.services.llm.token_tracker import track_llm_usage_scope
from app.services.pr_analysis_service import analysis_service
from app.services.pr_review_service import fetch_pull_request
from app.services.rag_service import rag_service
from app.services.repository_service import repository_service
from app.services.review_history_service import review_history_service

logger = logging.getLogger(__name__)

_RECOVERABLE_MARKERS = (
    "rate limit",
    "timeout",
    "timed out",
    "temporarily unavailable",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
    "connection reset",
    "connection aborted",
    "429",
    "502",
    "503",
    "504",
)


def is_recoverable_error(exc: Exception) -> bool:
    """Return True only for transient external/network errors safe to retry."""
    if isinstance(
        exc,
        (
            LookupError,
            ValueError,
            PermissionError,
            SoftTimeLimitExceeded,
        ),
    ):
        return False

    if isinstance(exc, (ConnectionError, TimeoutError, RedisError)):
        return True

    cause = exc.__cause__
    if isinstance(exc, GithubException):
        return _is_recoverable_github_exception(exc)
    if isinstance(cause, GithubException):
        return _is_recoverable_github_exception(cause)
    if isinstance(cause, (ConnectionError, TimeoutError, RedisError)):
        return True

    message = str(exc).lower()
    return any(marker in message for marker in _RECOVERABLE_MARKERS)


def _is_recoverable_github_exception(exc: GithubException) -> bool:
    if exc.status in (429, 500, 502, 503, 504):
        return True
    return bool(exc.status == 403 and "rate limit" in str(exc.data).lower())


def _is_incomplete_ai_review(report: dict[str, Any], saved_status: str) -> bool:
    ai_status = str(report.get("ai_review_status") or "").strip().lower()
    report_status = str(report.get("status") or "").strip().lower()
    return (
        saved_status in {"partial", "incomplete", "failed"}
        or ai_status in {"partial", "failed"}
        or report_status in {"partial", "incomplete", "failed"}
    )


def _summarize_incomplete_ai_errors(report: dict[str, Any]) -> str:
    errors = report.get("errors") or []
    ai_errors = [str(err) for err in errors if "ai review" in str(err).lower()]
    selected = ai_errors or [str(err) for err in errors]
    if selected:
        return "; ".join(selected[:5])
    return "AI review incomplete: one or more batches failed."


def _make_progress_reporter(task: Any, db: Any, task_id: str):
    def _report(stage: str) -> None:
        job_service.update_progress(db, task_id, stage=stage)
        progress = STAGE_PROGRESS_MAP.get(stage)
        task.update_state(
            state="PROGRESS",
            meta={"stage": stage, "progress": progress},
        )

    return _report


def _handle_task_exception(
    task: Any,
    db: Any,
    task_id: str,
    stage: str,
    exc: Exception,
) -> None:
    if is_recoverable_error(exc) and task.request.retries < task.max_retries:
        countdown = min(120, 5 * (2**task.request.retries))
        logger.warning(
            "Recoverable error in task %s at stage '%s' (retry %s/%s): %s",
            task_id,
            stage,
            task.request.retries + 1,
            task.max_retries,
            exc,
        )
        job_service.mark_retry(
            db,
            task_id,
            stage=stage,
            error_message=str(exc),
        )
        raise task.retry(exc=exc, countdown=countdown)

    err_msg = (
        "Task exceeded soft time limit."
        if isinstance(exc, SoftTimeLimitExceeded)
        else str(exc)
    )
    logger.error(
        "Task %s failed at stage '%s': %s",
        task_id,
        stage,
        err_msg,
    )
    job_service.mark_failure(
        db,
        task_id,
        error_message=err_msg,
        stage=stage,
    )
    job_service.push_dead_letter(
        task_id=task_id,
        task_name=str(getattr(task, "name", "unknown")),
        error_message=err_msg,
        stage=stage,
    )
    raise exc



def _resolve_worker_execution_context(
    db: Any,
    *,
    user_id: int,
    owner: str,
    repo_name: str,
    existing_job: Any = None,
    organization_id: int | None = None,
    repository_id: int | None = None,
    required_capabilities: tuple[str, ...] = ("contents",),
) -> tuple[User, Repository | None, str | None, int | None]:
    """Validate initiating user, repo membership, and installation credentials at worker execution time."""
    user = db.get(User, user_id)
    if user is None:
        raise LookupError("Authenticated user record not found.")
    if not user.is_active:
        raise PermissionError("User account is deactivated.")

    effective_repo_id = (
        repository_id
        if repository_id is not None
        else (existing_job.repository_id if existing_job is not None else None)
    )
    effective_org_id = (
        organization_id
        if organization_id is not None
        else (existing_job.organization_id if existing_job is not None else None)
    )

    repo: Repository | None = None
    if effective_repo_id is not None:
        repo = db.get(Repository, effective_repo_id)
        if repo is None:
            raise LookupError("Target repository not found.")
    else:
        norm = f"{owner.strip()}/{repo_name.strip()}".lower()
        repo = db.scalar(
            select(Repository).where(
                Repository.organization_id.is_not(None),
                Repository.status != "disconnected",
                func.lower(Repository.full_name) == norm,
            )
        )
        if repo is None:
            repo = db.scalar(
                select(Repository).where(
                    Repository.organization_id.is_(None),
                    Repository.user_id == user.id,
                    Repository.status != "disconnected",
                    func.lower(Repository.full_name) == norm,
                )
            )

    if repo is not None and repo.organization_id is not None:
        if effective_org_id is not None and repo.organization_id != effective_org_id:
            raise PermissionError("Repository does not match job organization context.")
        authorization_service.check_repo_permission(
            db,
            user_id=user.id,
            repository_id=repo.id,
            permission=PERM_REVIEW_RUN,
            require_active_repo=True,
            use_cache=False,
        )
        set_log_context(organization_id=repo.organization_id)
        if existing_job is not None and existing_job.organization_id != repo.organization_id:
            existing_job.organization_id = repo.organization_id
            db.commit()

        token: str | None = None
        if repo.github_installation_id is not None:
            for cap in required_capabilities:
                token = github_app_service.get_repository_installation_token(
                    db,
                    repository=repo,
                    required_capability=cap,
                    required_level="read",
                )
        else:
            token = auth_service.decrypt_github_token(user.encrypted_github_token)
        return user, repo, token, repo.organization_id

    if effective_org_id is not None:
        raise PermissionError("Legacy repository cannot execute in an organization context.")

    if repo is not None:
        if repo.status == "disconnected":
            raise LookupError("Repository is disconnected.")
        if repo.user_id != user.id:
            raise PermissionError("Not authorized to review this repository.")

    return user, repo, auth_service.decrypt_github_token(user.encrypted_github_token), None


def _assert_org_context_still_authorized(
    db: Any,
    *,
    repository: Repository,
    user_id: int,
) -> None:
    """Re-verify org/repo/member/installation state right before persisting worker outputs."""
    if repository.organization_id is None:
        return
    db.expire(repository)
    authorization_service.check_repo_permission(
        db,
        user_id=user_id,
        repository_id=repository.id,
        permission=PERM_REVIEW_RUN,
        require_active_repo=True,
        use_cache=False,
    )
    if repository.github_installation_id is not None:
        inst = db.get(GitHubInstallation, repository.github_installation_id)
        if inst is None or inst.status != "active":
            raise PermissionError("GitHub App installation is revoked or suspended.")


@celery_app.task(
    name="codesentinel.tasks.repository_review",
    bind=True,
    max_retries=3,
    soft_time_limit=600,
    time_limit=660,
)
def repository_review_task(
    self,
    *,
    owner: str,
    repo_name: str,
    branch: str = "main",
    user_id: int,
    organization_id: int | None = None,
    repository_id: int | None = None,
    enable_multi_agent: bool = False,
    generate_tests: bool = True,
) -> dict[str, Any]:
    """Run an asynchronous code review on a repository branch and save to PostgreSQL."""
    task_id = str(self.request.id or "")
    started = time.monotonic()
    db = SessionLocal()

    with log_context(job_id=task_id, user_id=user_id, organization_id=organization_id):
        try:
            return _execute_repository_review_task(
                self,
                db=db,
                task_id=task_id,
                owner=owner,
                repo_name=repo_name,
                branch=branch,
                user_id=user_id,
                organization_id=organization_id,
                repository_id=repository_id,
                enable_multi_agent=enable_multi_agent,
                generate_tests=generate_tests,
                started=started,
            )
        finally:
            db.close()


def _execute_repository_review_task(
    task: Any,
    *,
    db: Any,
    task_id: str,
    owner: str,
    repo_name: str,
    branch: str,
    user_id: int,
    enable_multi_agent: bool,
    started: float,
    organization_id: int | None = None,
    repository_id: int | None = None,
    generate_tests: bool = True,
) -> dict[str, Any]:
    current_stage = "Initializing review"
    self = task
    try:
        existing_job = job_service.get_job_raw(db, task_id)
        if existing_job is not None and existing_job.status in TERMINAL_JOB_STATUSES:
            logger.info(
                "Skipping duplicate execution of terminal job task_id=%s status=%s",
                task_id,
                existing_job.status,
            )
            return existing_job.result or {
                "status": existing_job.status,
                "review_id": existing_job.review_id,
            }

        job_service.mark_started(db, task_id, stage=current_stage)
        report_progress = _make_progress_reporter(self, db, task_id)

        user, pre_repo, scoped_gh_token, resolved_org_id = _resolve_worker_execution_context(
            db,
            user_id=user_id,
            owner=owner,
            repo_name=repo_name,
            existing_job=existing_job,
            organization_id=organization_id,
            repository_id=repository_id,
            required_capabilities=("contents",),
        )

        current_stage = "Fetching repository data"
        report_progress(current_stage)

        with github_token_scope(scoped_gh_token):
            if pre_repo is not None and pre_repo.organization_id is not None:
                repository = pre_repo
            else:
                repository = repository_service.register_repository(
                    db=db,
                    owner=owner,
                    repo_name=repo_name,
                    user=user,
                )
            job_service.update_progress(
                db,
                task_id,
                stage=current_stage,
                repository_id=repository.id,
            )

            repo = github_services.get_repo(owner, repo_name)
            branch_info = github_services.get_branch(repo, branch)
            commit_sha = branch_info.commit.sha
            source_files = github_services.get_source_file(owner, repo_name, branch)

        soft_limit = float(
            getattr(task, "soft_time_limit", None)
            or settings.CELERY_TASK_SOFT_TIME_LIMIT
            or 300
        )
        job_deadline = started + max(30.0, soft_limit - 20.0)
        initial_state = {
            "files": source_files,
            "is_private": bool(getattr(repo, "private", False)),
            "generate_tests": generate_tests,
            "job_deadline_monotonic": job_deadline,
            "static_findings": [],
            "security_findings": [],
            "bug_findings": [],
            "quality_findings": [],
            "ai_review": {},
            "generated_tests": [],
            "errors": [],
        }

        def _stage_hook(stage: str) -> None:
            nonlocal current_stage
            current_stage = stage
            report_progress(stage)

        run_config = None
        if enable_multi_agent:
            initial_state.update({
                "enable_multi_agent": True,
                "use_llm": True,
                "repository": repository.full_name,
                "branch": branch,
                "commit_sha": commit_sha,
                "organization_id": resolved_org_id,
                "repository_id": repository.id,
                "user_id": user.id,
            })
            run_config = {"configurable": {"db": db}}
            try:
                rag_service.index_files(
                    repository_name=repository.full_name,
                    branch=branch,
                    commit_sha=commit_sha,
                    files=source_files,
                    organization_id=resolved_org_id,
                    repository_id=repository.id,
                    db=db,
                )
            except Exception as rag_exc:
                if is_fatal_cancellation_error(rag_exc):
                    raise
                logger.warning("RAG indexing skipped for %s: %s", repository.full_name, rag_exc)
                initial_state["rag_status"] = {
                    "status": "fallback_non_rag",
                    "degraded": True,
                    "reason": str(rag_exc)[:200],
                }

        with track_llm_usage_scope() as llm_acc, job_deadline_scope(job_deadline):
            workflow_result = (
                run_review_workflow(
                    initial_state=initial_state,
                    on_progress=_stage_hook,
                    run_config=run_config,
                )
                if run_config is not None
                else run_review_workflow(
                    initial_state=initial_state,
                    on_progress=_stage_hook,
                )
            )
        report = workflow_result.get("report", {})
        llm_snapshot = llm_acc.snapshot()
        if llm_snapshot["calls"] > 0 and isinstance(report, dict):
            report["llm_telemetry"] = llm_snapshot

        _assert_org_context_still_authorized(db, repository=repository, user_id=user.id)

        current_stage = "Saving results to PostgreSQL"
        report_progress(current_stage)

        saved = review_history_service.save_repository_review(
            db=db,
            repository=repository,
            branch=branch,
            commit_sha=commit_sha,
            report=report,
        )
        set_log_context(review_id=saved["review_id"])

        result_payload = {
            "review_id": saved["review_id"],
            "repository_id": repository.id,
            "branch": branch,
            "commit_sha": commit_sha,
            "status": saved["status"],
        }
        duration = time.monotonic() - started
        metrics_registry.record_review_duration(
            review_type="repository",
            duration_seconds=duration,
        )
        if _is_incomplete_ai_review(report, saved["status"]):
            job_service.mark_failure(
                db,
                task_id,
                error_message=_summarize_incomplete_ai_errors(report),
                stage=current_stage,
                review_id=saved["review_id"],
                repository_id=repository.id,
                result=result_payload,
            )
            metrics_registry.record_celery_task(
                task_name="codesentinel.tasks.repository_review",
                status="failure",
                duration_seconds=duration,
            )
            return result_payload
        job_service.mark_success(
            db,
            task_id,
            review_id=saved["review_id"],
            repository_id=repository.id,
            result=result_payload,
        )
        metrics_registry.record_celery_task(
            task_name="codesentinel.tasks.repository_review",
            status="success",
            duration_seconds=duration,
        )
        return result_payload
    except Exception as exc:  # noqa: BLE001
        metrics_registry.record_celery_task(
            task_name="codesentinel.tasks.repository_review",
            status="failure",
            duration_seconds=time.monotonic() - started,
        )
        _handle_task_exception(self, db, task_id, current_stage, exc)


@celery_app.task(
    name="codesentinel.tasks.pull_request_review",
    bind=True,
    max_retries=3,
)
def pull_request_review_task(
    self,
    *,
    owner: str,
    repo_name: str,
    pull_number: int,
    user_id: int,
    organization_id: int | None = None,
    repository_id: int | None = None,
    enable_multi_agent: bool = False,
) -> dict[str, Any]:
    """Run an asynchronous PR analysis, generate comments, and save to PostgreSQL."""
    task_id = str(self.request.id or "")
    started = time.monotonic()
    db = SessionLocal()

    with log_context(job_id=task_id, user_id=user_id, organization_id=organization_id):
        try:
            return _execute_pull_request_review_task(
                self,
                db=db,
                task_id=task_id,
                owner=owner,
                repo_name=repo_name,
                pull_number=pull_number,
                user_id=user_id,
                organization_id=organization_id,
                repository_id=repository_id,
                enable_multi_agent=enable_multi_agent,
                started=started,
            )
        finally:
            db.close()


def _execute_pull_request_review_task(
    task: Any,
    *,
    db: Any,
    task_id: str,
    owner: str,
    repo_name: str,
    pull_number: int,
    user_id: int,
    enable_multi_agent: bool,
    started: float,
    organization_id: int | None = None,
    repository_id: int | None = None,
) -> dict[str, Any]:
    current_stage = "Initializing review"
    self = task
    try:
        existing_job = job_service.get_job_raw(db, task_id)
        if existing_job is not None and existing_job.status in TERMINAL_JOB_STATUSES:
            logger.info(
                "Skipping duplicate execution of terminal job task_id=%s status=%s",
                task_id,
                existing_job.status,
            )
            return existing_job.result or {
                "status": existing_job.status,
                "review_id": existing_job.review_id,
            }

        job_service.mark_started(db, task_id, stage=current_stage)
        report_progress = _make_progress_reporter(self, db, task_id)

        user, pre_repo, scoped_gh_token, resolved_org_id = _resolve_worker_execution_context(
            db,
            user_id=user_id,
            owner=owner,
            repo_name=repo_name,
            existing_job=existing_job,
            organization_id=organization_id,
            repository_id=repository_id,
            required_capabilities=("contents", "pull_requests"),
        )

        current_stage = "Fetching repository data"
        report_progress(current_stage)

        with github_token_scope(scoped_gh_token):
            if pre_repo is not None and pre_repo.organization_id is not None:
                repository = pre_repo
            else:
                repository = repository_service.register_repository(
                    db=db,
                    owner=owner,
                    repo_name=repo_name,
                    user=user,
                )
            job_service.update_progress(
                db,
                task_id,
                stage=current_stage,
                repository_id=repository.id,
            )

            current_stage = "Fetching pull request changes"
            report_progress(current_stage)

            pr_data = fetch_pull_request(
                owner=owner,
                repo_name=repo_name,
                pull_number=pull_number,
            )

        def _stage_hook(stage: str) -> None:
            nonlocal current_stage
            current_stage = stage
            report_progress(stage)

        if enable_multi_agent:
            analysis_result = analysis_service.analyze_pull_request(
                pr_data,
                on_progress=_stage_hook,
                enable_multi_agent=True,
                organization_id=resolved_org_id,
                repository_id=repository.id,
                user_id=user.id,
                db=db,
                repository_full_name=repository.full_name,
            )
        else:
            analysis_result = analysis_service.analyze_pull_request(
                pr_data,
                on_progress=_stage_hook,
            )

        _assert_org_context_still_authorized(db, repository=repository, user_id=user.id)

        current_stage = "Saving results to PostgreSQL"
        report_progress(current_stage)

        report = analysis_result.get("report", {})
        saved = review_history_service.save_review(
            db=db,
            pr_data=pr_data,
            report=report,
            review_comments=analysis_result.get("review_comments", []),
            repository=repository,
        )
        set_log_context(review_id=saved["review_id"])

        result_payload = {
            "review_id": saved["review_id"],
            "pull_request_id": saved["pull_request_id"],
            "repository_id": repository.id,
            "head_sha": pr_data["head_sha"],
            "status": saved["status"],
        }
        duration = time.monotonic() - started
        metrics_registry.record_review_duration(
            review_type="pull_request",
            duration_seconds=duration,
        )
        if _is_incomplete_ai_review(report, saved["status"]):
            job_service.mark_failure(
                db,
                task_id,
                error_message=_summarize_incomplete_ai_errors(report),
                stage=current_stage,
                review_id=saved["review_id"],
                repository_id=repository.id,
                pull_request_id=saved["pull_request_id"],
                result=result_payload,
            )
            metrics_registry.record_celery_task(
                task_name="codesentinel.tasks.pull_request_review",
                status="failure",
                duration_seconds=duration,
            )
            return result_payload
        job_service.mark_success(
            db,
            task_id,
            review_id=saved["review_id"],
            repository_id=repository.id,
            pull_request_id=saved["pull_request_id"],
            result=result_payload,
        )
        metrics_registry.record_celery_task(
            task_name="codesentinel.tasks.pull_request_review",
            status="success",
            duration_seconds=duration,
        )
        return result_payload
    except Exception as exc:  # noqa: BLE001
        metrics_registry.record_celery_task(
            task_name="codesentinel.tasks.pull_request_review",
            status="failure",
            duration_seconds=time.monotonic() - started,
        )
        _handle_task_exception(self, db, task_id, current_stage, exc)
