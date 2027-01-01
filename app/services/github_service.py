import base64
import contextlib
import contextvars
from collections.abc import Iterator

from github import Auth, Github

from app.config import settings

class GitHubTokenMissingError(RuntimeError):
    """Raised when no GitHub token is available for the current repository or session."""


_GITHUB_TOKEN_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "codesentinel_github_token",
    default=None,
)


@contextlib.contextmanager
def github_token_scope(token: str | None) -> Iterator[None]:
    """Bind a user-scoped GitHub OAuth/PAT token for the current execution context."""
    cleaned = token.strip() if isinstance(token, str) and token.strip() else None
    if cleaned is None:
        yield
        return
    ctx_token = _GITHUB_TOKEN_CTX.set(cleaned)
    try:
        yield
    finally:
        _GITHUB_TOKEN_CTX.reset(ctx_token)


class GithubServices:
    def __init__(self):
        self._default_client: Github | None = None
        self._default_token: str | None = None

    @property
    def github(self) -> Github:
        return self._get_client()

    @property
    def user(self):
        return self.github.get_user()

    def _get_client(self, token: str | None = None) -> Github:
        scoped_token = token or _GITHUB_TOKEN_CTX.get()
        if scoped_token:
            return Github(auth=Auth.Token(scoped_token))

        if settings.ALLOW_GLOBAL_GITHUB_TOKEN_FALLBACK:
            configured = (settings.GITHUB_TOKEN or "").strip()
            if configured:
                if self._default_client is None or self._default_token != configured:
                    self._default_client = Github(auth=Auth.Token(configured))
                    self._default_token = configured
                return self._default_client

        raise GitHubTokenMissingError(
            "GitHub authentication token is not available for this repository or session."
        )

    def get_authenticated_user(self) -> dict:
        """Return the authenticated GitHub user's identity metadata."""
        gh_user = self._get_client().get_user()
        return {
            "github_user_id": gh_user.id,
            "username": gh_user.login,
            "email": getattr(gh_user, "email", None),
            "avatar_url": getattr(gh_user, "avatar_url", None),
        }

    @staticmethod
    def get_user_by_token(token: str) -> dict:
        """Verify a caller-supplied GitHub token and return its user identity and verified email."""
        client = Github(auth=Auth.Token(token))
        gh_user = client.get_user()
        email = getattr(gh_user, "email", None)
        email_verified = False
        try:
            emails = gh_user.get_emails()
            primary_verified = next(
                (item for item in emails if getattr(item, "verified", False) and getattr(item, "primary", False)),
                None,
            )
            any_verified = primary_verified or next(
                (item for item in emails if getattr(item, "verified", False)),
                None,
            )
            if any_verified is not None:
                email = getattr(any_verified, "email", email)
                email_verified = True
        except Exception:  # noqa: BLE001
            email_verified = False

        return {
            "github_user_id": gh_user.id,
            "username": gh_user.login,
            "email": email,
            "email_verified": email_verified,
            "avatar_url": getattr(gh_user, "avatar_url", None),
        }

    def verify_connection(self):
        "Verify Connection"
        gh_user = self._get_client().get_user()
        return {
            "github_user_id": gh_user.id,
            "username": gh_user.login,
            "name": gh_user.name,
            "status": "connected",
        }

    def get_repo(self, owner: str, repo_name: str):
        repo = self._get_client().get_repo(f"{owner}/{repo_name}")
        if not repo:
            raise ValueError(f"Repository Not Foud for the Name {repo_name}")
        return repo

    def get_branches(self, owner: str, repo_name: str):
        repo = self.get_repo(owner, repo_name)
        branches = repo.get_branches()
        if not branches:
            return []
        return branches

    def get_branch(self, repo, branch_name: str):
        branch = repo.get_branch(branch_name)
        if not branch:
            raise ValueError(f"Branch is not Found for this name {branch_name}")
        return branch

    def get_repo_detail(self, owner: str, repo_name: str):
        "Get List of Repo's"
        repo = self.get_repo(owner, repo_name)
        return {
            "github_repo_id": repo.id,
            "name": repo.name,
            "full_name": repo.full_name,
            "description": repo.description,
            "language": repo.language,
            "private": repo.private,
            "default_branch": repo.default_branch,
            "stars": repo.stargazers_count,
            "url": repo.html_url,
        }

    def get_branches_detail(self, owner: str, repo_name: str):
        "Return list of Branches in the Repo"
        branches = self.get_branches(owner, repo_name)
        return [
            {
                "branch_name": bran.name or "",
                "protected": bran.protected,
            }
            for bran in branches
        ]

    def get_source_file(self, owner: str, repo: str, branch_name: str = "main"):
        "Get the source file"
        repo_obj = self.get_repo(owner, repo)
        branch_info = self.get_branch(repo_obj, branch_name)

        tree = repo_obj.get_git_tree(
            branch_info.commit.sha,
            recursive=True,
        )

        if tree.truncated:
            raise ValueError("Repository is too large to retrieve in one tree request")

        supported_extensions = (
            ".py",
            ".java",
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
            ".ts",
            ".tsx",
        )
        ignored_dirs = {
            "node_modules",
            "venv",
            ".venv",
            "dist",
            "build",
            "target",
            "out",
            "coverage",
            ".next",
            "__pycache__",
            ".git",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
        }

        files = []
        for item in tree.tree:
            if item.type != "blob":
                continue
            parts = item.path.split("/")
            if any(part in ignored_dirs for part in parts):
                continue
            lower_path = item.path.lower()
            if lower_path.endswith((".min.js", ".min.mjs", ".min.cjs", ".bundle.js")):
                continue
            if not lower_path.endswith(supported_extensions):
                continue
            if item.size > 500_000:
                continue

            blob = repo_obj.get_git_blob(item.sha)
            content = base64.b64decode(blob.content).decode("utf-8", errors="replace")
            files.append({
                "file_path": item.path,
                "language": self.detect_language(item.path),
                "size": item.size,
                "content": content,
            })

        return files

    def get_repository_snapshot(
        self,
        owner: str,
        repo_name: str,
        branch_name: str = "main",
        max_files: int = 250,
    ) -> dict:
        """Fetch source files and non-secret manifest files for repository context building."""
        repo = self.get_repo(owner, repo_name)
        branch_info = self.get_branch(repo, branch_name)
        commit_sha = branch_info.commit.sha

        tree = repo.get_git_tree(commit_sha, recursive=True)
        if tree.truncated:
            raise ValueError("Repository is too large to retrieve in one tree request")

        source_extensions = (
            ".py",
            ".java",
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
            ".ts",
            ".tsx",
            ".go",
            ".rs",
            ".rb",
            ".php",
            ".c",
            ".cpp",
            ".cs",
            ".kt",
        )
        manifest_names = {
            "pyproject.toml",
            "requirements.txt",
            "requirements-app.txt",
            "package.json",
            "go.mod",
            "cargo.toml",
            "pom.xml",
            "build.gradle",
            "dockerfile",
        }
        ignored_dirs = {
            "node_modules",
            "venv",
            ".venv",
            "dist",
            "build",
            "target",
            "out",
            "coverage",
            ".next",
            "__pycache__",
            ".git",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
        }

        tree_paths: list[str] = []
        files: list[dict] = []
        manifests: list[dict] = []

        for item in tree.tree:
            if item.type != "blob":
                continue

            parts = item.path.split("/")
            if any(part in ignored_dirs for part in parts):
                continue

            filename_lower = parts[-1].lower()
            # Never fetch secret or credential files.
            if (
                filename_lower == ".env"
                or filename_lower.startswith(".env.")
                or filename_lower.endswith((".pem", ".key", ".p12", ".pfx"))
                or "secret" in filename_lower
                or "credential" in filename_lower
            ):
                continue

            tree_paths.append(item.path)

            is_manifest = filename_lower in manifest_names or filename_lower.startswith(
                "dockerfile."
            )
            is_source = item.path.lower().endswith(source_extensions) and not item.path.lower().endswith((".min.js", ".min.mjs", ".min.cjs", ".bundle.js"))

            if not is_manifest and not is_source:
                continue
            if item.size > 500_000:
                continue
            if is_source and len(files) >= max_files:
                continue

            blob = repo.get_git_blob(item.sha)
            content = base64.b64decode(blob.content).decode("utf-8", errors="replace")

            entry = {
                "file_path": item.path,
                "language": (
                    "Config" if is_manifest else self.detect_language(item.path)
                ),
                "size": item.size,
                "content": content,
            }
            if is_manifest:
                manifests.append(entry)
            else:
                files.append(entry)

        return {
            "github_repo_id": repo.id,
            "full_name": repo.full_name,
            "branch": branch_name,
            "commit_sha": commit_sha,
            "tree_paths": tree_paths,
            "files": files,
            "manifests": manifests,
        }

    def list_pull_requests(
        self,
        owner: str,
        repo_name: str,
        state: str = "open",
        limit: int = 20,
    ) -> list[dict]:
        """List pull requests from GitHub for a repository."""
        repo = self.get_repo(owner, repo_name)
        pulls = repo.get_pulls(state=state, sort="updated", direction="desc")
        results: list[dict] = []
        for pr in pulls:
            results.append({
                "github_repo_id": repo.id,
                "number": pr.number,
                "title": pr.title,
                "state": pr.state,
                "base_branch": pr.base.ref,
                "head_branch": pr.head.ref,
                "head_sha": pr.head.sha,
                "html_url": pr.html_url,
            })
            if len(results) >= limit:
                break
        return results

    @staticmethod
    def detect_language(file_path: str):
        extension = file_path.rsplit(".", 1)[-1].lower()
        languages = {
            "py": "Python",
            "java": "Java",
            "js": "JavaScript",
            "jsx": "JavaScript",
            "mjs": "JavaScript",
            "cjs": "JavaScript",
            "ts": "TypeScript",
            "tsx": "TypeScript",
            "go": "Go",
            "rs": "Rust",
            "rb": "Ruby",
            "php": "PHP",
            "c": "C",
            "cpp": "C++",
            "cs": "C#",
            "kt": "Kotlin",
        }
        return languages.get(extension, "Unknown")


github_services = GithubServices()
