from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.models import (
    Finding,
    PullRequest,
    Repository,
    Review,
    ReviewComment,
    TestExecution,
)
from app.services.authorization_service import (
    PERM_PR_READ,
    PERM_REVIEW_READ,
    authorization_service,
)
from app.services.organization_service import organization_service
from app.services.review_memory_service import review_memory_service


class ReviewHistoryService:
    """Service for persisting and querying pull request and repository review history."""

    def save_review(
        self,
        db: Session,
        pr_data: dict,
        report: dict,
        review_comments: list[dict],
        github_review_id: int | None = None,
        repository: Repository | None = None,
        user_id: int | None = None,
    ) -> dict:
        """Persist a pull request, review, findings, comments, and test execution results."""
        try:
            target_repo = repository or self._resolve_repository(
                db=db,
                github_repo_id=pr_data.get("github_repo_id"),
                user_id=user_id,
            )

            pull_number = pr_data["pull_number"]
            pr_html_url = (
                pr_data.get("html_url")
                or f"{target_repo.html_url}/pull/{pull_number}"
            )

            pull_request = db.scalar(
                select(PullRequest).where(
                    PullRequest.repository_id == target_repo.id,
                    PullRequest.number == pull_number,
                )
            )

            if pull_request is None:
                pull_request = PullRequest(
                    repository_id=target_repo.id,
                    number=pull_number,
                    title=pr_data["title"],
                    state=pr_data["state"],
                    base_branch=pr_data["base_branch"],
                    head_branch=pr_data["head_branch"],
                    head_sha=pr_data["head_sha"],
                    html_url=pr_html_url,
                )
                db.add(pull_request)
                db.flush()
            else:
                pull_request.title = pr_data["title"]
                pull_request.state = pr_data["state"]
                pull_request.base_branch = pr_data["base_branch"]
                pull_request.head_branch = pr_data["head_branch"]
                pull_request.head_sha = pr_data["head_sha"]
                pull_request.html_url = pr_html_url

            review = Review(
                pull_request_id=pull_request.id,
                repository_id=target_repo.id,
                review_type="pull_request",
                branch=pr_data["head_branch"],
                head_sha=pr_data["head_sha"],
                status=self._resolve_review_status(report, github_review_id=github_review_id),
                overall_risk=str(report.get("overall_risk", "unknown")).lower(),
                summary=report.get("summary", ""),
                report=report,
                github_review_id=github_review_id,
                published_at=datetime.now(UTC) if github_review_id else None,
            )
            db.add(review)
            db.flush()

            self._persist_findings_and_tests(db=db, review=review, report=report)

            for comment in review_comments:
                line = comment.get("line")
                file_path = comment.get("file_path")
                body = comment.get("body")
                if not file_path or line is None or not body:
                    continue

                db.add(
                    ReviewComment(
                        review_id=review.id,
                        file_path=file_path,
                        line=int(line),
                        severity=str(comment.get("severity", "info")).lower(),
                        body=body,
                        github_comment_id=comment.get("github_comment_id"),
                        status=comment.get("status")
                        or ("published" if github_review_id else "draft"),
                    )
                )

            db.commit()
            self._record_review_memory_safe(
                db=db,
                repository_id=target_repo.id,
                review_id=review.id,
                commit_sha=pr_data["head_sha"],
                report=report,
            )

            return {
                "review_id": review.id,
                "pull_request_id": pull_request.id,
                "repository_id": target_repo.id,
                "status": review.status,
            }
        except Exception:
            db.rollback()
            raise

    def save_repository_review(
        self,
        db: Session,
        repository: Repository,
        branch: str,
        commit_sha: str,
        report: dict,
    ) -> dict:
        """Persist a branch-level repository code review, findings, and test results."""
        try:
            review = Review(
                pull_request_id=None,
                repository_id=repository.id,
                review_type="repository",
                branch=branch,
                head_sha=commit_sha,
                status=self._resolve_review_status(report),
                overall_risk=str(report.get("overall_risk", "unknown")).lower(),
                summary=report.get("summary", ""),
                report=report,
            )
            db.add(review)
            db.flush()

            self._persist_findings_and_tests(db=db, review=review, report=report)

            db.commit()
            self._record_review_memory_safe(
                db=db,
                repository_id=repository.id,
                review_id=review.id,
                commit_sha=commit_sha,
                report=report,
            )

            return {
                "review_id": review.id,
                "repository_id": repository.id,
                "status": review.status,
            }
        except Exception:
            db.rollback()
            raise

    def mark_review_published(
        self,
        db: Session,
        github_review_id: int,
        review_url: str | None = None,
        review_id: int | None = None,
        repository_id: int | None = None,
        pull_number: int | None = None,
        head_sha: str | None = None,
        published_at: datetime | None = None,
        mark_comments_published: bool = False,
    ) -> Review:
        """Mark a saved review as published and persist its GitHub review ID."""
        try:
            review: Review | None = None

            if review_id is not None:
                review = db.scalar(
                    select(Review)
                    .options(
                        joinedload(Review.pull_request).joinedload(
                            PullRequest.repository
                        ),
                        selectinload(Review.comments),
                    )
                    .where(Review.id == review_id)
                )
                if review is not None and repository_id is not None:
                    repo_id = (
                        review.pull_request.repository_id
                        if review.pull_request is not None
                        else review.repository_id
                    )
                    if repo_id != repository_id:
                        raise PermissionError(
                            "Review does not belong to the specified repository."
                        )
            elif (
                repository_id is not None
                and pull_number is not None
                and head_sha is not None
            ):
                review = db.scalar(
                    select(Review)
                    .join(PullRequest, Review.pull_request_id == PullRequest.id)
                    .options(selectinload(Review.comments))
                    .where(
                        PullRequest.repository_id == repository_id,
                        PullRequest.number == pull_number,
                        Review.head_sha == head_sha,
                    )
                    .order_by(Review.created_at.desc(), Review.id.desc())
                )

            if review is None:
                raise LookupError("Matching review record not found.")

            review.status = "published"
            review.github_review_id = github_review_id
            review.github_review_url = review_url
            review.published_at = published_at or datetime.now(UTC)

            if mark_comments_published:
                for comment in review.comments:
                    if comment.status == "draft":
                        comment.status = "published"

            db.commit()
            db.refresh(review)
            return review
        except Exception:
            db.rollback()
            raise

    def list_repositories(
        self,
        db: Session,
        user_id: int,
        limit: int = 20,
        offset: int = 0,
        *,
        organization_id: int | None = None,
    ) -> tuple[list[Repository], int]:
        """Return paginated repositories accessible to user_id and total count."""
        if organization_id is not None:
            organization_service.get_active_org_and_membership(
                db, org_id=organization_id, user_id=user_id
            )
        access_filter = authorization_service.accessible_repository_filter(
            user_id=user_id,
            organization_id=organization_id,
        )
        total = db.scalar(
            select(func.count(Repository.id)).where(access_filter)
        ) or 0
        items = list(
            db.scalars(
                select(Repository)
                .where(access_filter)
                .order_by(Repository.created_at.desc(), Repository.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        return items, total

    def list_pull_requests(
        self,
        db: Session,
        repository_id: int,
        user_id: int,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[PullRequest], int]:
        """Return paginated pull requests for an owned repository."""
        self._get_owned_repository(db=db, repository_id=repository_id, user_id=user_id)

        total = db.scalar(
            select(func.count(PullRequest.id)).where(
                PullRequest.repository_id == repository_id
            )
        ) or 0
        items = list(
            db.scalars(
                select(PullRequest)
                .where(PullRequest.repository_id == repository_id)
                .order_by(PullRequest.created_at.desc(), PullRequest.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        return items, total

    def list_reviews(
        self,
        db: Session,
        pull_request_id: int,
        user_id: int,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Review], int]:
        """Return paginated reviews for a pull request owned by user_id."""
        self._get_owned_pull_request(
            db=db,
            pull_request_id=pull_request_id,
            user_id=user_id,
        )

        total = db.scalar(
            select(func.count(Review.id)).where(
                Review.pull_request_id == pull_request_id
            )
        ) or 0
        items = list(
            db.scalars(
                select(Review)
                .where(Review.pull_request_id == pull_request_id)
                .order_by(Review.created_at.desc(), Review.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        return items, total

    def get_repository_pr_counts(
        self,
        db: Session,
        repository_ids: list[int],
    ) -> dict[int, int]:
        """Return number of persisted pull requests per repository ID."""
        if not repository_ids:
            return {}
        rows = db.execute(
            select(PullRequest.repository_id, func.count(PullRequest.id))
            .where(PullRequest.repository_id.in_(repository_ids))
            .group_by(PullRequest.repository_id)
        ).all()
        return {repo_id: count for repo_id, count in rows}

    def list_all_reviews(
        self,
        db: Session,
        user_id: int,
        *,
        organization_id: int | None = None,
        repository_id: int | None = None,
        pull_request_id: int | None = None,
        review_type: str | None = None,
        status: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Review], int]:
        """Return paginated reviews across repositories accessible to user_id."""
        if organization_id is not None:
            organization_service.get_active_org_and_membership(
                db, org_id=organization_id, user_id=user_id
            )
        if repository_id is not None:
            self._get_owned_repository(
                db=db, repository_id=repository_id, user_id=user_id, permission=PERM_REVIEW_READ
            )
        if pull_request_id is not None:
            self._get_owned_pull_request(db=db, pull_request_id=pull_request_id, user_id=user_id)

        filters = [
            authorization_service.accessible_repository_filter(
                user_id=user_id,
                organization_id=organization_id,
            )
        ]
        if repository_id is not None:
            filters.append(Repository.id == repository_id)
        if pull_request_id is not None:
            filters.append(Review.pull_request_id == pull_request_id)
        if review_type is not None:
            filters.append(Review.review_type == review_type.strip())
        if status is not None:
            filters.append(Review.status == status.strip())

        base_join = (
            select(Review)
            .outerjoin(PullRequest, Review.pull_request_id == PullRequest.id)
            .join(
                Repository,
                func.coalesce(Review.repository_id, PullRequest.repository_id) == Repository.id,
            )
            .where(*filters)
        )

        total = db.scalar(
            select(func.count()).select_from(base_join.subquery())
        ) or 0

        items = list(
            db.scalars(
                base_join
                .options(
                    joinedload(Review.pull_request),
                    joinedload(Review.repository),
                )
                .order_by(Review.created_at.desc(), Review.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        return items, total

    def get_dashboard_summary(
        self,
        db: Session,
        user_id: int,
        *,
        organization_id: int | None = None,
    ) -> dict:
        """Compute real review, finding, and test execution metrics for user_id."""
        if organization_id is not None:
            organization_service.get_active_org_and_membership(
                db, org_id=organization_id, user_id=user_id
            )
        access_filter = authorization_service.accessible_repository_filter(
            user_id=user_id,
            organization_id=organization_id,
        )

        total_repositories = db.scalar(
            select(func.count(Repository.id)).where(access_filter)
        ) or 0

        total_pull_requests = db.scalar(
            select(func.count(PullRequest.id))
            .join(Repository, PullRequest.repository_id == Repository.id)
            .where(access_filter)
        ) or 0

        user_reviews_subq = (
            select(Review.id.label("review_id"))
            .outerjoin(PullRequest, Review.pull_request_id == PullRequest.id)
            .join(
                Repository,
                func.coalesce(Review.repository_id, PullRequest.repository_id) == Repository.id,
            )
            .where(access_filter)
            .subquery()
        )

        total_reviews = db.scalar(
            select(func.count()).select_from(user_reviews_subq)
        ) or 0

        severity_rows = db.execute(
            select(func.lower(Finding.severity), func.count(Finding.id))
            .join(user_reviews_subq, Finding.review_id == user_reviews_subq.c.review_id)
            .group_by(func.lower(Finding.severity))
        ).all()

        severity_distribution = {
            "critical": 0,
            "high": 0,
            "medium": 0,
            "low": 0,
            "info": 0,
        }
        total_findings = 0
        for sev, count in severity_rows:
            total_findings += count
            if sev in severity_distribution:
                severity_distribution[sev] = count

        critical_high_findings = (
            severity_distribution["critical"] + severity_distribution["high"]
        )

        test_rows = db.execute(
            select(func.lower(TestExecution.status), func.count(TestExecution.id))
            .join(
                user_reviews_subq,
                TestExecution.review_id == user_reviews_subq.c.review_id,
            )
            .group_by(func.lower(TestExecution.status))
        ).all()

        passed_tests = 0
        failed_tests = 0
        skipped_tests = 0
        for test_status, count in test_rows:
            if test_status == "passed":
                passed_tests += count
            elif test_status in ("failed", "error", "timeout"):
                failed_tests += count
            elif test_status == "skipped":
                skipped_tests += count

        recent_reviews_orms = list(
            db.scalars(
                select(Review)
                .outerjoin(PullRequest, Review.pull_request_id == PullRequest.id)
                .join(
                    Repository,
                    func.coalesce(Review.repository_id, PullRequest.repository_id) == Repository.id,
                )
                .options(
                    joinedload(Review.pull_request).joinedload(PullRequest.repository),
                    joinedload(Review.repository),
                    selectinload(Review.findings),
                )
                .where(access_filter)
                .order_by(Review.created_at.desc(), Review.id.desc())
                .limit(10)
            )
        )

        recent_reviews = []
        for rev in recent_reviews_orms:
            repo_obj = rev.repository or (
                rev.pull_request.repository if rev.pull_request is not None else None
            )
            recent_reviews.append({
                "id": rev.id,
                "review_type": rev.review_type,
                "repository_id": repo_obj.id if repo_obj is not None else rev.repository_id,
                "repository_full_name": repo_obj.full_name if repo_obj is not None else None,
                "pull_request_id": rev.pull_request_id,
                "pull_request_number": rev.pull_request.number if rev.pull_request else None,
                "pull_request_title": rev.pull_request.title if rev.pull_request else None,
                "branch": rev.branch,
                "head_sha": rev.head_sha,
                "status": rev.status,
                "overall_risk": rev.overall_risk,
                "total_findings": len(rev.findings),
                "created_at": rev.created_at,
            })

        return {
            "total_repositories": total_repositories,
            "total_pull_requests": total_pull_requests,
            "total_reviews": total_reviews,
            "total_findings": total_findings,
            "critical_high_findings": critical_high_findings,
            "severity_distribution": severity_distribution,
            "passed_test_executions": passed_tests,
            "failed_test_executions": failed_tests,
            "skipped_test_executions": skipped_tests,
            "recent_reviews": recent_reviews,
        }

    def get_pr_review_status_map(
        self,
        db: Session,
        user_id: int,
        github_repo_id: int,
        *,
        repository_id: int | None = None,
    ) -> dict[int, dict]:
        """Return latest persisted review status keyed by PR number for an accessible repo."""
        access_filter = authorization_service.accessible_repository_filter(user_id=user_id)
        if repository_id is not None:
            repo = db.scalar(
                select(Repository).where(
                    Repository.id == repository_id,
                    access_filter,
                )
            )
        else:
            repo = db.scalar(
                select(Repository).where(
                    Repository.github_repo_id == github_repo_id,
                    access_filter,
                )
            )
        if repo is None:
            return {}

        prs = list(
            db.scalars(
                select(PullRequest)
                .options(selectinload(PullRequest.reviews))
                .where(PullRequest.repository_id == repo.id)
            )
        )
        status_map: dict[int, dict] = {}
        for pr in prs:
            latest_review = (
                max(pr.reviews, key=lambda r: (r.created_at, r.id))
                if pr.reviews
                else None
            )
            status_map[pr.number] = {
                "pull_request_id": pr.id,
                "reviewed": latest_review is not None,
                "latest_review_id": latest_review.id if latest_review else None,
                "latest_review_status": latest_review.status if latest_review else None,
            }
        return status_map

    def get_review_detail(
        self,
        db: Session,
        review_id: int,
        user_id: int,
    ) -> Review:
        """Fetch full review details including findings, comments, and test executions."""
        review = db.scalar(
            select(Review)
            .options(
                joinedload(Review.pull_request).joinedload(PullRequest.repository),
                joinedload(Review.repository),
                selectinload(Review.findings),
                selectinload(Review.comments),
                selectinload(Review.test_executions),
            )
            .where(Review.id == review_id)
        )
        if review is None:
            raise LookupError("Review not found.")

        repo_obj = (
            review.pull_request.repository
            if review.pull_request is not None
            else review.repository
        )
        if repo_obj is None:
            raise PermissionError("Not authorized to access this review.")
        if repo_obj.organization_id is not None:
            authorization_service.check_repo_permission(
                db,
                user_id=user_id,
                repository_id=repo_obj.id,
                permission=PERM_REVIEW_READ,
            )
            return review
        if repo_obj.user_id != user_id:
            raise PermissionError("Not authorized to access this review.")
        return review

    def _persist_findings_and_tests(
        self,
        db: Session,
        review: Review,
        report: dict,
    ) -> None:
        for finding in report.get("static_findings", []):
            db.add(self._build_static_finding(review.id, finding))

        for finding in report.get("ai_findings", []):
            db.add(self._build_ai_finding(review.id, finding))

        test_result = report.get("test_execution_results")
        if isinstance(test_result, dict) and test_result:
            db.add(
                TestExecution(
                    review_id=review.id,
                    framework=self._resolve_test_framework(report, test_result),
                    status=str(test_result.get("status", "unknown")).lower(),
                    duration_seconds=test_result.get("duration_seconds"),
                    results=test_result,
                )
            )

    @staticmethod
    def _resolve_repository(
        db: Session,
        github_repo_id: int | None,
        user_id: int | None,
    ) -> Repository:
        if github_repo_id is None:
            raise ValueError("github_repo_id is required when repository is not supplied.")

        stmt = select(Repository).where(Repository.github_repo_id == github_repo_id)
        if user_id is not None:
            stmt = stmt.where(Repository.user_id == user_id)

        repository = db.scalar(stmt)
        if repository is None:
            raise LookupError("Repository is not registered.")
        return repository

    @staticmethod
    def _get_owned_repository(
        db: Session,
        repository_id: int,
        user_id: int,
        *,
        permission: str = PERM_PR_READ,
    ) -> Repository:
        repository = db.scalar(
            select(Repository).where(Repository.id == repository_id)
        )
        if repository is None:
            raise LookupError("Repository not found.")
        if repository.organization_id is not None:
            authorization_service.check_repo_permission(
                db,
                user_id=user_id,
                repository_id=repository.id,
                permission=permission,
            )
            return repository
        if repository.status == "disconnected":
            raise LookupError("Repository not found.")
        if repository.user_id != user_id:
            raise PermissionError("Not authorized to access this repository.")
        return repository

    @staticmethod
    def _get_owned_pull_request(
        db: Session,
        pull_request_id: int,
        user_id: int,
    ) -> PullRequest:
        pull_request = db.scalar(
            select(PullRequest)
            .options(joinedload(PullRequest.repository))
            .where(PullRequest.id == pull_request_id)
        )
        if pull_request is None:
            raise LookupError("Pull request not found.")
        if pull_request.repository.organization_id is not None:
            authorization_service.check_repo_permission(
                db,
                user_id=user_id,
                repository_id=pull_request.repository_id,
                permission=PERM_REVIEW_READ,
            )
            return pull_request
        if pull_request.repository.user_id != user_id:
            raise PermissionError("Not authorized to access this pull request.")
        return pull_request

    @staticmethod
    def _build_static_finding(review_id: int, finding: dict) -> Finding:
        tool = finding.get("tool")
        rule_id = finding.get("rule_id")
        if finding.get("title"):
            title = finding["title"]
        elif tool and rule_id:
            title = f"[{tool}] {rule_id}"
        else:
            title = rule_id or "Static analysis finding"

        return Finding(
            review_id=review_id,
            source="static",
            tool=tool,
            rule_id=rule_id,
            file_path=finding.get("file_path", ""),
            category=finding.get("category", "unknown"),
            severity=str(finding.get("severity", "info")).lower(),
            title=title,
            description=finding.get("description") or finding.get("message", ""),
            line=finding.get("line"),
            confidence=finding.get("confidence"),
            recommendation=finding.get("recommendation") or finding.get("suggestion"),
        )

    @staticmethod
    def _build_ai_finding(review_id: int, finding: dict) -> Finding:
        return Finding(
            review_id=review_id,
            source="ai",
            tool=None,
            rule_id=None,
            file_path=finding.get("file_path", ""),
            category=finding.get("category", "unknown"),
            severity=str(finding.get("severity", "info")).lower(),
            title=finding.get("title", "AI review finding"),
            description=finding.get("description", ""),
            line=finding.get("line"),
            confidence=finding.get("confidence"),
            recommendation=finding.get("recommendation"),
        )

    @staticmethod
    def _resolve_review_status(
        report: dict,
        *,
        github_review_id: int | None = None,
    ) -> str:
        if github_review_id:
            return "published"
        ai_status = str(report.get("ai_review_status") or "").strip().lower()
        if ai_status in {"partial", "failed"}:
            return ai_status
        report_status = str(report.get("status") or "").strip().lower()
        if report_status in {"partial", "incomplete", "failed"}:
            return report_status
        return "completed"

    @staticmethod
    def _resolve_test_framework(report: dict, test_result: dict) -> str:
        if test_result.get("framework"):
            return str(test_result["framework"])
        frameworks = sorted(
            {
                str(test["framework"])
                for test in report.get("generated_tests", [])
                if test.get("framework")
            }
        )
        if frameworks:
            return ", ".join(frameworks)
        return "pytest"


    @staticmethod
    def _record_review_memory_safe(
        *,
        db: Session,
        repository_id: int,
        review_id: int,
        commit_sha: str | None,
        report: dict,
    ) -> None:
        all_findings = list(report.get("static_findings") or []) + list(
            report.get("ai_findings") or []
        )
        if not all_findings:
            return
        reviewed_files = {
            str(f.get("file_path"))
            for f in all_findings
            if f.get("file_path")
        }
        try:
            review_memory_service.record_review_findings(
                db=db,
                repository_id=repository_id,
                review_id=review_id,
                commit_sha=commit_sha,
                findings=all_findings,
                reviewed_files=reviewed_files,
            )
        except Exception:  # noqa: BLE001
            db.rollback()


review_history_service = ReviewHistoryService()
