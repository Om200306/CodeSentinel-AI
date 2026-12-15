import re
from pathlib import PurePosixPath

_GITHUB_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,253}[A-Za-z0-9]?$")


def validate_github_slug(value: str, field_name: str = "identifier") -> str:
    """Validate a GitHub owner or repository name to prevent path/SSRF injection."""
    cleaned = value.strip()
    if (
        not cleaned
        or len(cleaned) > 255
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or not _GITHUB_SLUG_RE.match(cleaned)
    ):
        raise ValueError(f"Invalid GitHub {field_name}.")
    return cleaned


def validate_branch_name(value: str) -> str:
    """Validate a git branch/ref name against traversal and control characters."""
    cleaned = value.strip()
    if (
        not cleaned
        or len(cleaned) > 255
        or cleaned.startswith(("-", "/"))
        or cleaned.endswith(("/", ".lock"))
        or ".." in cleaned
        or "//" in cleaned
        or any(ch in cleaned for ch in ("\\", "~", "^", ":", "?", "*", "[", " ", "\t", "\r", "\n", "\x00"))
    ):
        raise ValueError("Invalid git branch name.")
    return cleaned


def validate_safe_file_path(value: str) -> str:
    """Validate a relative repository file path without traversal or backslashes."""
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 1000 or "\x00" in cleaned or "\\" in cleaned:
        raise ValueError("Invalid file path.")
    posix = PurePosixPath(cleaned)
    if posix.is_absolute() or not posix.parts or ".." in posix.parts:
        raise ValueError("Unsafe file path: path traversal is not allowed.")
    return cleaned


def validate_repo_full_name(value: str) -> str:
    """Validate an 'owner/repo' repository identifier."""
    cleaned = value.strip()
    if cleaned.count("/") != 1:
        raise ValueError("Repository name must be in 'owner/repo' format.")
    owner, repo = cleaned.split("/", 1)
    return f"{validate_github_slug(owner, 'owner')}/{validate_github_slug(repo, 'repo_name')}"
