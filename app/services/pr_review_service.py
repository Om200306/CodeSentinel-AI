from github.GithubException import GithubException

from app.services.diff_parser import get_added_lines
from app.services.github_service import github_services


def fetch_pull_request(
    owner: str,
    repo_name: str,
    pull_number: int
):
    try:
        repo = github_services.get_repo(owner , repo_name)
        pr = repo.get_pull(pull_number)

        changed_files = []

        for file in pr.get_files():

            content = None

            # Deleted files don't exist at the head commit.
            if file.status != "removed":
                try:
                    source_file = repo.get_contents(
                        file.filename,
                        ref=pr.head.sha
                    )

                    # Avoid processing very large files.
                    if source_file.size <= 500_000:
                        content = source_file.decoded_content.decode(
                            "utf-8",
                            errors="replace"
                        )

                except GithubException:
                    content = None

            changed_files.append({
                "filename": file.filename,
                "status": file.status,
                "additions": file.additions,
                "deletions": file.deletions,
                "changes": file.changes,
                "patch": file.patch,
                "content": content
            })

        return {
            "github_repo_id": repo.id,
            "owner": owner,
            "repo_name": repo_name,
            "pull_number": pull_number,
            "title": pr.title,
            "state": pr.state,
            "base_branch": pr.base.ref,
            "head_branch": pr.head.ref,
            "base_sha": pr.base.sha,
            "head_sha": pr.head.sha,
            "html_url": pr.html_url,
            "is_private": bool(getattr(repo, "private", False)),
            "changed_files": changed_files
        }

    except GithubException as exc:
        raise RuntimeError(
            f"GitHub API error: {exc.data}"
        ) from exc


def validate_review_comments(pr, comments: list[dict]):

    changed_files = {
        file.filename: file
        for file in pr.get_files()
    }

    validated_comments = []
    seen = set()

    for comment in comments:

        path = comment["file_path"]
        line = comment["line"]
        body = comment["body"].strip()
        side = comment.get("side", "RIGHT")

        if path not in changed_files:
            raise ValueError(
                f"File is not part of this PR: {path}"
            )

        if side != "RIGHT":
            raise ValueError(
                "Only RIGHT-side comments are supported."
            )

        if not body:
            raise ValueError(
                f"Empty comment for {path}:{line}"
            )

        file_key = changed_files[path]

        added_lines = get_added_lines(file_key.patch)

        if line not in added_lines:
            raise ValueError(
                f"Line {line} is not an added line in {path}"
            )

        key = (path, line)

        if key in seen:
            raise ValueError(
                f"Duplicate comment at {path}:{line}"
            )

        seen.add(key)

        validated_comments.append({
            "path": path,
            "line": line,
            "side": "RIGHT",
            "body": body
        })

    return validated_comments


def publish_review(
    owner: str,
    repo_name: str,
    pull_number: int,
    event: str,
    body: str,
    comments: list[dict],
    expected_head_sha: str
):

    allowed_events = {
        "COMMENT",
        "APPROVE",
        "REQUEST_CHANGES"
    }

    if event not in allowed_events:
        raise ValueError("Invalid review event")

    repo = github_services.get_repo(owner,repo_name)

    pr = repo.get_pull(pull_number)

    # Prevent publishing against a changed PR.
    if pr.head.sha != expected_head_sha:
        raise ValueError(
            "PR head commit changed. Analyze the PR again."
        )

    # Inline comments must reference changed lines.
    review_comments = validate_review_comments(pr,comments)

    if event == "APPROVE" and review_comments:
        raise ValueError(
            "Do not combine an approval with inline comments. "
            "Submit a COMMENT review first, then approve separately."
        )

    # Publish the review.
    review = pr.create_review(
        commit=repo.get_commit(expected_head_sha),
        body=body,
        event=event,
        comments=review_comments
    )

    return {
        "review_id": review.id,
        "review_url": review.html_url,
        "state": review.state,
        "submitted_at": (
            review.submitted_at.isoformat()
            if review.submitted_at
            else None
        )
    }

