import contextlib
import json
import logging
import math
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, TypeVar

from app.config import settings
from app.core.security import redact_secrets

try:
    from celery.exceptions import SoftTimeLimitExceeded as _SoftTimeLimitExceeded
    from celery.exceptions import TimeLimitExceeded as _TimeLimitExceeded
except ImportError:  # pragma: no cover
    class _SoftTimeLimitExceeded(Exception):
        pass

    class _TimeLimitExceeded(Exception):
        pass


def _is_fatal_cancellation(exc: BaseException) -> bool:
    import asyncio
    return isinstance(
        exc,
        (
            _SoftTimeLimitExceeded,
            _TimeLimitExceeded,
            KeyboardInterrupt,
            SystemExit,
            asyncio.CancelledError,
        ),
    )

logger = logging.getLogger(__name__)

T = TypeVar("T")

_SEVERITY_RANK = {
    "critical": 4,
    "high": 3,
    "medium": 2,
    "low": 1,
    "info": 0,
}

_RISK_RANK = {
    "critical": 3,
    "high": 2,
    "medium": 1,
    "low": 0,
}

_RETRY_AFTER_RE = re.compile(
    r"try again in\s+(?:(\d+(?:\.\d+)?)m)?\s*(\d+(?:\.\d+)?)s",
    re.IGNORECASE,
)


def estimate_tokens(text: str) -> int:
    """Conservatively estimate LLM token count without requiring network access."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 3.0))


def estimate_json_tokens(payload: Any) -> int:
    """Estimate token count for a JSON-serializable object in compact form."""
    if payload is None:
        return 0
    serialized = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return estimate_tokens(serialized)


def truncate_for_log(value: Any, max_chars: int | None = None) -> str:
    """Safely format and truncate potentially large LLM payloads for logging."""
    limit = max_chars if max_chars is not None else settings.LLM_LOG_RAW_PREVIEW_CHARS
    if value is None:
        return "<None>"
    text = str(value).replace("\r", "\\r").replace("\n", "\\n")
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... [truncated, total_chars={len(text)}]"


def get_effective_input_budget(
    reserved_prompt_tokens: int = 0,
    *,
    model_max_input: int | None = None,
    model_tpm_limit: int | None = None,
    model_output_reserve: int | None = None,
) -> int:
    """Compute per-request input token budget from ModelSpec and TPM/input limits."""
    tpm_limit = max(1000, int(model_tpm_limit or settings.LLM_TPM_LIMIT or 8000))
    output_reserve = max(200, int(model_output_reserve or settings.LLM_OUTPUT_TOKEN_RESERVE or 1500))
    configured_max_input = max(400, int(model_max_input or settings.LLM_MAX_INPUT_TOKENS or 4000))

    tpm_input_cap = max(400, tpm_limit - output_reserve)
    effective_cap = min(configured_max_input, tpm_input_cap)
    return max(250, effective_cap - max(0, reserved_prompt_tokens))


_EXCLUDED_DIR_PARTS: frozenset[str] = frozenset({
    "node_modules",
    ".git",
    "dist",
    "build",
    "target",
    "out",
    "coverage",
    ".next",
    ".nuxt",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "venv",
    ".venv",
    "env",
})

_EXCLUDED_LOCKFILES: frozenset[str] = frozenset({
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "pipfile.lock",
    "cargo.lock",
    "composer.lock",
    "gemfile.lock",
    "uv.lock",
})

_EXCLUDED_BINARY_OR_DATA_EXTS: frozenset[str] = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg", ".pdf",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".jar", ".war",
    ".whl", ".egg", ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".a",
    ".pyc", ".pyo", ".class", ".woff", ".woff2", ".ttf", ".eot",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".parquet", ".avro", ".feather",
    ".sqlite", ".db", ".csv", ".tsv", ".npy", ".npz", ".pkl", ".pt", ".onnx",
})


def filter_reviewable_files(
    files: list[dict[str, Any]],
    *,
    max_file_bytes: int = 300_000,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Exclude build/vendor/binary/minified/lock files and record skipped entries with reasons."""
    kept: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    seen_paths: set[str] = set()

    for entry in files:
        path = str(entry.get("file_path") or entry.get("filename") or "").strip()
        if not path:
            continue
        norm_path = path.replace("\\", "/")
        if norm_path in seen_paths:
            continue
        seen_paths.add(norm_path)

        parts = [part.lower() for part in norm_path.split("/") if part]
        basename = parts[-1] if parts else ""

        if any(part in _EXCLUDED_DIR_PARTS for part in parts[:-1]):
            skipped.append({"file_path": path, "reason": "excluded_directory"})
            continue
        if basename in _EXCLUDED_LOCKFILES:
            skipped.append({"file_path": path, "reason": "lockfile"})
            continue
        if basename.endswith((".min.js", ".min.css", ".bundle.js", ".map")):
            skipped.append({"file_path": path, "reason": "minified_or_generated_asset"})
            continue
        if any(basename.endswith(ext) for ext in _EXCLUDED_BINARY_OR_DATA_EXTS):
            skipped.append({"file_path": path, "reason": "binary_or_dataset"})
            continue

        content = entry.get("content")
        if not isinstance(content, str) or not content.strip():
            skipped.append({"file_path": path, "reason": "empty_or_missing_content"})
            continue
        if "\x00" in content[:4096]:
            skipped.append({"file_path": path, "reason": "binary_content"})
            continue
        if len(content.encode("utf-8", errors="ignore")) > max_file_bytes:
            skipped.append({"file_path": path, "reason": "exceeds_max_file_size"})
            continue

        kept.append(entry)

    return kept, skipped


def prioritize_files_for_review(
    files: list[dict[str, Any]],
    *,
    focus_files: list[str] | None = None,
    static_findings: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Order files so focus files and files with static/cross-file signals are analyzed first."""
    focus_set = {f for f in (focus_files or []) if f}
    finding_counts: dict[str, int] = {}
    for finding in static_findings or []:
        fp = str(finding.get("file_path") or "")
        if fp:
            finding_counts[fp] = finding_counts.get(fp, 0) + 1

    def _score(entry: dict[str, Any]) -> tuple[int, int, int]:
        path = str(entry.get("file_path") or "")
        is_focus = 1 if path in focus_set else 0
        hits = finding_counts.get(path, 0)
        is_test = 1 if ("test" in path.lower()) else 0
        return (is_focus, hits, -is_test)

    return sorted(files, key=_score, reverse=True)


def deduplicate_rag_chunks(chunks: list[dict[str, Any]], *, max_items: int = 8) -> list[dict[str, Any]]:
    """Remove duplicate RAG chunks across overlapping retrieval hits."""
    seen: set[tuple[Any, ...]] = set()
    unique: list[dict[str, Any]] = []
    for chunk in chunks:
        key = (
            chunk.get("file_path"),
            chunk.get("start_line"),
            chunk.get("end_line"),
            chunk.get("function_name"),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(chunk)
        if len(unique) >= max_items:
            break
    return unique


def compress_prompt_whitespace(text: str) -> str:
    """Collapse excessive blank lines while preserving indentation and line semantics."""
    if not text:
        return ""
    lines = [line.rstrip() for line in text.splitlines()]
    collapsed: list[str] = []
    blank_run = 0
    for line in lines:
        if not line:
            blank_run += 1
            if blank_run <= 1:
                collapsed.append("")
        else:
            blank_run = 0
            collapsed.append(line)
    return "\n".join(collapsed).strip()


def chunk_file_by_tokens(
    file_dict: dict[str, Any],
    max_chunk_tokens: int,
    overlap_lines: int | None = None,
) -> list[dict[str, Any]]:
    """Split a source file into line-preserving chunks bounded by max_chunk_tokens."""
    file_path = file_dict.get("file_path", "unknown")
    language = file_dict.get("language", "unknown")
    content = file_dict.get("content") or ""
    budget = max(100, int(max_chunk_tokens))
    overlap = (
        max(0, int(settings.LLM_CHUNK_OVERLAP_LINES))
        if overlap_lines is None
        else max(0, int(overlap_lines))
    )

    lines = content.splitlines(keepends=True)
    total_lines = max(1, len(lines))

    if not lines or estimate_tokens(content) <= budget:
        return [
            {
                "file_path": file_path,
                "language": language,
                "start_line": 1,
                "end_line": total_lines,
                "total_lines": total_lines,
                "chunk_index": 1,
                "total_chunks": 1,
                "content": content,
            }
        ]

    chunks: list[dict[str, Any]] = []
    idx = 0
    max_chars_per_line_slice = max(120, budget * 3)

    while idx < len(lines):
        line_text = lines[idx]
        if estimate_tokens(line_text) > budget:
            for offset in range(0, len(line_text), max_chars_per_line_slice):
                chunks.append(
                    {
                        "file_path": file_path,
                        "language": language,
                        "start_line": idx + 1,
                        "end_line": idx + 1,
                        "total_lines": total_lines,
                        "content": line_text[offset : offset + max_chars_per_line_slice],
                    }
                )
            idx += 1
            continue

        start_idx = idx
        current_parts: list[str] = []
        current_tokens = 0

        while idx < len(lines):
            candidate = lines[idx]
            candidate_tokens = estimate_tokens(candidate)
            if current_parts and current_tokens + candidate_tokens > budget:
                break
            if not current_parts and candidate_tokens > budget:
                break
            current_parts.append(candidate)
            current_tokens += candidate_tokens
            idx += 1

        end_idx = idx
        chunks.append(
            {
                "file_path": file_path,
                "language": language,
                "start_line": start_idx + 1,
                "end_line": end_idx,
                "total_lines": total_lines,
                "content": "".join(current_parts),
            }
        )

        if idx >= len(lines):
            break

        if overlap > 0:
            idx = max(start_idx + 1, end_idx - overlap)

    total_chunks = len(chunks)
    for position, chunk in enumerate(chunks, start=1):
        chunk["chunk_index"] = position
        chunk["total_chunks"] = total_chunks

    return chunks


def build_token_batches(
    files: list[dict[str, Any]],
    max_batch_tokens: int,
    overlap_lines: int | None = None,
    per_item_overhead_tokens: int = 45,
) -> list[list[dict[str, Any]]]:
    """Chunk files if needed and group chunks into token-bounded batches."""
    if not files:
        return []

    budget = max(200, int(max_batch_tokens))
    max_chunk_tokens = max(120, budget - per_item_overhead_tokens)

    all_chunks: list[dict[str, Any]] = []
    for file_dict in files:
        all_chunks.extend(
            chunk_file_by_tokens(
                file_dict,
                max_chunk_tokens=max_chunk_tokens,
                overlap_lines=overlap_lines,
            )
        )

    batches: list[list[dict[str, Any]]] = []
    current_batch: list[dict[str, Any]] = []
    current_tokens = 0

    for chunk in all_chunks:
        chunk_tokens = estimate_tokens(chunk["content"]) + per_item_overhead_tokens
        if current_batch and current_tokens + chunk_tokens > budget:
            batches.append(current_batch)
            current_batch = []
            current_tokens = 0
        current_batch.append(chunk)
        current_tokens += chunk_tokens

    if current_batch:
        batches.append(current_batch)

    return batches


def filter_findings_for_batch(
    findings: list[dict[str, Any]],
    batch_chunks: list[dict[str, Any]],
    max_tokens: int,
) -> list[dict[str, Any]]:
    """Select findings relevant to files/line ranges in a batch within max_tokens."""
    if not findings or not batch_chunks or max_tokens <= 0:
        return []

    ranges_by_file: dict[str, list[tuple[int, int]]] = {}
    for chunk in batch_chunks:
        path = chunk.get("file_path")
        if not path:
            continue
        start_line = int(chunk.get("start_line") or 1)
        end_line = int(chunk.get("end_line") or start_line)
        ranges_by_file.setdefault(path, []).append((start_line, end_line))

    selected: list[dict[str, Any]] = []
    used_tokens = 2  # JSON array brackets

    for finding in findings:
        path = finding.get("file_path")
        if path not in ranges_by_file:
            continue

        line = finding.get("line")
        if isinstance(line, int) and not any(
            start <= line <= end for start, end in ranges_by_file[path]
        ):
            continue

        finding_tokens = estimate_json_tokens(finding) + 1
        if selected and used_tokens + finding_tokens > max_tokens:
            break
        if not selected and finding_tokens > max_tokens:
            continue
        selected.append(finding)
        used_tokens += finding_tokens

    return selected


def deduplicate_ai_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate AI review findings across batches while preserving file/line info."""
    deduped: list[dict[str, Any]] = []
    index_by_key: dict[tuple[Any, ...], int] = {}

    for finding in findings:
        file_path = str(finding.get("file_path") or "").strip()
        category = str(finding.get("category") or "").strip().lower()
        title = str(finding.get("title") or "").strip().lower()
        line = finding.get("line")
        evidence = str(finding.get("evidence") or "").strip()

        key = (file_path, line, category, title)
        if key in index_by_key:
            existing_idx = index_by_key[key]
            deduped[existing_idx] = _pick_stronger_finding(deduped[existing_idx], finding)
            continue

        # Also catch duplicates from overlapping chunk lines with matching title & evidence.
        overlap_idx = None
        if evidence:
            for idx, existing in enumerate(deduped):
                if (
                    str(existing.get("file_path") or "").strip() == file_path
                    and str(existing.get("category") or "").strip().lower() == category
                    and str(existing.get("title") or "").strip().lower() == title
                    and str(existing.get("evidence") or "").strip() == evidence
                ):
                    overlap_idx = idx
                    break

        if overlap_idx is not None:
            deduped[overlap_idx] = _pick_stronger_finding(deduped[overlap_idx], finding)
            continue

        index_by_key[key] = len(deduped)
        deduped.append(finding)

    return deduped


def _pick_stronger_finding(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    first_score = (
        _SEVERITY_RANK.get(str(first.get("severity", "info")).lower(), 0),
        float(first.get("confidence") or 0.0),
        1 if first.get("line") is not None else 0,
    )
    second_score = (
        _SEVERITY_RANK.get(str(second.get("severity", "info")).lower(), 0),
        float(second.get("confidence") or 0.0),
        1 if second.get("line") is not None else 0,
    )
    return second if second_score > first_score else first


def deduplicate_optimizations(
    suggestions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Deduplicate optimization suggestions across batches."""
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, Any]] = []
    for item in suggestions:
        key = (
            str(item.get("file_path") or "").strip(),
            str(item.get("title") or "").strip().lower(),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def merge_overall_risk(risks: list[str]) -> str:
    """Select the highest risk level across reviewed batches."""
    if not risks:
        return "low"
    return max(
        (str(risk).lower() for risk in risks),
        key=lambda r: _RISK_RANK.get(r, -1),
    )


class LLMRateLimiter:
    """Centralized per-worker concurrency, cooldown, and TPM budget coordinator."""

    def __init__(
        self,
        *,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock_fn
        self._lock = threading.Lock()
        self._capacity = max(1, int(settings.LLM_MAX_CONCURRENT_REQUESTS))
        self._semaphore = threading.BoundedSemaphore(self._capacity)
        self._cooldown_until: float = 0.0
        self._token_events: deque[tuple[float, int]] = deque()
        self._in_flight: int = 0
        self.peak_concurrency: int = 0

    def _sync_capacity_locked(self) -> None:
        configured = max(1, int(settings.LLM_MAX_CONCURRENT_REQUESTS))
        if configured != self._capacity and self._in_flight == 0:
            self._capacity = configured
            self._semaphore = threading.BoundedSemaphore(configured)

    def set_cooldown(self, delay_seconds: float) -> None:
        if delay_seconds <= 0:
            return
        with self._lock:
            target = self._clock() + delay_seconds
            self._cooldown_until = max(self._cooldown_until, target)

    def clear_cooldown(self) -> None:
        with self._lock:
            self._cooldown_until = 0.0

    def record_token_usage(self, total_tokens: int) -> None:
        if total_tokens <= 0:
            return
        now = self._clock()
        with self._lock:
            self._token_events.append((now, int(total_tokens)))
            self._prune_old_tokens_locked(now)

    def current_tpm_usage(self) -> int:
        now = self._clock()
        with self._lock:
            self._prune_old_tokens_locked(now)
            return sum(tokens for _, tokens in self._token_events)

    def _prune_old_tokens_locked(self, now: float) -> None:
        cutoff = now - 60.0
        while self._token_events and self._token_events[0][0] < cutoff:
            self._token_events.popleft()

    @contextlib.contextmanager
    def slot(
        self,
        *,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> Iterator[None]:
        """Acquire a bounded per-worker LLM request slot and honor active cooldowns."""
        with self._lock:
            self._sync_capacity_locked()
            sem = self._semaphore

        sem.acquire()
        try:
            while True:
                with self._lock:
                    remaining = self._cooldown_until - self._clock()
                if remaining <= 0:
                    break
                sleep_fn(remaining)

            with self._lock:
                self._in_flight += 1
                self.peak_concurrency = max(self.peak_concurrency, self._in_flight)
            yield
        finally:
            with self._lock:
                self._in_flight = max(0, self._in_flight - 1)
            sem.release()


llm_rate_limiter = LLMRateLimiter()


def _extract_status_code(exc: Exception) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    resp_status = getattr(response, "status_code", None) if response is not None else None
    if isinstance(resp_status, int):
        return resp_status
    return None


def _is_retryable_llm_error(exc: Exception) -> bool:
    """Return True only for rate-limit (429/TPM) and transient network/server errors.

    Permanent HTTP 400/401/403/404/422 errors, schema validation errors, and
    response parsing errors are never retried.
    """
    if isinstance(exc, ValueError):
        return False

    exc_name = type(exc).__name__.lower()
    if exc_name in {
        "badrequesterror",
        "authenticationerror",
        "permissiondeniederror",
        "notfounderror",
        "unprocessableentityerror",
        "outputparserexception",
        "validationerror",
        "jsondecodeerror",
    }:
        return False

    status_code = _extract_status_code(exc)
    if status_code is not None and 400 <= status_code < 500 and status_code != 429:
        return False

    message = str(exc).lower()
    non_retryable_markers = (
        "json_validate_failed",
        "failed to validate json",
        "invalid schema",
        "invalid_request_error",
    )
    if any(marker in message for marker in non_retryable_markers):
        return False

    if exc_name in {
        "ratelimiterror",
        "apitimeouterror",
        "apiconnectionerror",
        "internalservererror",
        "timeouterror",
        "connectionerror",
    }:
        return True

    if status_code in {429, 500, 502, 503, 504}:
        return True

    retry_markers = (
        "rate limit",
        "rate_limit_exceeded",
        "tpm",
        "tokens per minute",
        "too many requests",
        "429",
        "timeout",
        "timed out",
        "temporarily unavailable",
        "service unavailable",
        "connection reset",
        "connection aborted",
        "502",
        "503",
        "504",
    )
    return any(marker in message for marker in retry_markers)


def _parse_retry_after_header(retry_after: Any) -> float | None:
    if retry_after is None:
        return None
    raw = str(retry_after).strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt - datetime.now(UTC)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError):
        return None


def _extract_retry_delay_seconds(
    exc: Exception,
    attempt: int,
    base_delay: float,
    max_delay: float,
) -> float:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) if response is not None else None
    if headers and hasattr(headers, "get"):
        retry_after = headers.get("retry-after") or headers.get("Retry-After")
        parsed_header = _parse_retry_after_header(retry_after)
        if parsed_header is not None:
            return min(max_delay, max(0.1, parsed_header))

    match = _RETRY_AFTER_RE.search(str(exc))
    if match:
        minutes = float(match.group(1) or 0.0)
        seconds = float(match.group(2) or 0.0)
        parsed = minutes * 60.0 + seconds
        if parsed > 0:
            return min(max_delay, parsed)

    return min(max_delay, base_delay * (2**attempt))


def invoke_with_retry(
    fn: Callable[[], T],
    *,
    operation_name: str,
    max_retries: int | None = None,
    base_delay: float | None = None,
    max_delay: float | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> T:
    """Execute an LLM call with centralized concurrency control and bounded backoff."""
    retries = (
        max(0, int(settings.LLM_MAX_RETRIES))
        if max_retries is None
        else max(0, int(max_retries))
    )
    base = (
        max(0.0, float(settings.LLM_RETRY_BASE_DELAY_SECONDS))
        if base_delay is None
        else max(0.0, float(base_delay))
    )
    cap = (
        max(base, float(settings.LLM_RETRY_MAX_DELAY_SECONDS))
        if max_delay is None
        else max(base, float(max_delay))
    )

    for attempt in range(retries + 1):
        try:
            with llm_rate_limiter.slot(sleep_fn=sleep_fn):
                return fn()
        except Exception as exc:
            if _is_fatal_cancellation(exc):
                raise
            retryable = _is_retryable_llm_error(exc)
            if not retryable or attempt >= retries:
                logger.error(
                    "%s failed (attempt %d/%d, retryable=%s): %s",
                    operation_name,
                    attempt + 1,
                    retries + 1,
                    retryable,
                    redact_secrets(str(exc)),
                )
                raise

            delay = _extract_retry_delay_seconds(exc, attempt, base, cap)
            if sleep_fn is time.sleep and delay > 0:
                llm_rate_limiter.set_cooldown(delay)
            logger.warning(
                "%s hit rate-limit/transient error on attempt %d/%d; retrying in %.2fs: %s",
                operation_name,
                attempt + 1,
                retries + 1,
                delay,
                exc,
            )
            if delay > 0:
                sleep_fn(delay)

    raise RuntimeError(f"{operation_name} exhausted retries unexpectedly")
