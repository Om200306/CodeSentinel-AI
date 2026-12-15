import logging
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MAX_OUTPUT_PREVIEW = 2000


def _coerce_text(value: Any) -> str:
    """Safely convert subprocess stdout/stderr payloads to text."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _truncate_output(value: Any, limit: int = _MAX_OUTPUT_PREVIEW) -> str:
    text = _coerce_text(value).strip()
    if len(text) <= limit:
        return text
    return f"{text[:limit]}... [truncated]"


def _is_completed_process_like(result: Any) -> bool:
    if isinstance(result, subprocess.CompletedProcess):
        return True
    if isinstance(result, (str, bytes)):
        return False
    return (
        hasattr(result, "returncode")
        and hasattr(result, "stdout")
        and hasattr(result, "stderr")
    )


class AnalyzerExecutionError(RuntimeError):
    """Error raised when a static analyzer subprocess fails or returns invalid output."""

    def __init__(
        self,
        message: str,
        *,
        tool: str,
        returncode: int | None = None,
        stdout: str | bytes | None = None,
        stderr: str | bytes | None = None,
        timed_out: bool = False,
        error_kind: str | None = None,
        config_key: str | None = None,
    ) -> None:
        super().__init__(message)
        self.tool = tool
        self.returncode = returncode
        self.stdout = _coerce_text(stdout)
        self.stderr = _coerce_text(stderr)
        self.timed_out = timed_out
        self.error_kind = error_kind
        self.config_key = config_key


def run_subprocess_command(
    command: list[str],
    *,
    tool_name: str,
    timeout: int = 30,
    cwd: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute an analyzer command and return a CompletedProcess-compatible object.

    Converts timeouts, missing executables, and unexpected OS/subprocess errors
    into ``AnalyzerExecutionError`` while preserving stdout, stderr, and exit codes.
    """
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired as exc:
        stderr_preview = _truncate_output(exc.stderr)
        detail = f"{tool_name} timed out after {timeout}s"
        if stderr_preview:
            detail = f"{detail}: {stderr_preview}"
        logger.warning("%s (command=%s)", detail, command)
        raise AnalyzerExecutionError(
            detail,
            tool=tool_name,
            stdout=exc.stdout,
            stderr=exc.stderr,
            timed_out=True,
        ) from exc
    except FileNotFoundError as exc:
        detail = f"{tool_name} executable not found: {exc}"
        logger.warning("%s (command=%s)", detail, command)
        raise AnalyzerExecutionError(
            detail,
            tool=tool_name,
            stderr=str(exc),
        ) from exc
    except Exception as exc:
        detail = f"{tool_name} execution failed unexpectedly: {exc}"
        logger.exception("%s (command=%s)", detail, command)
        raise AnalyzerExecutionError(
            detail,
            tool=tool_name,
            stderr=str(exc),
        ) from exc

    if not _is_completed_process_like(result):
        detail = (
            f"{tool_name} runner returned invalid result type "
            f"{type(result).__name__}; expected CompletedProcess"
        )
        logger.error(detail)
        raise AnalyzerExecutionError(
            detail,
            tool=tool_name,
            stdout=_coerce_text(result) if isinstance(result, (str, bytes)) else "",
        )

    return result


def ensure_exit_code(
    result: subprocess.CompletedProcess[str],
    *,
    tool_name: str,
    allowed_codes: tuple[int, ...] = (0, 1),
) -> None:
    """Verify analyzer subprocess returncode and raise with preserved stderr/stdout."""
    if not _is_completed_process_like(result):
        raise AnalyzerExecutionError(
            f"{tool_name} returned invalid result type {type(result).__name__}",
            tool=tool_name,
            stdout=_coerce_text(result) if isinstance(result, (str, bytes)) else "",
        )

    if result.returncode not in allowed_codes:
        stderr_preview = _truncate_output(result.stderr)
        stdout_preview = _truncate_output(result.stdout)
        error_detail = stderr_preview or stdout_preview or "no output"
        message = (
            f"{tool_name} failed with exit code {result.returncode}: {error_detail}"
        )
        logger.warning(message)
        raise AnalyzerExecutionError(
            message,
            tool=tool_name,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
        )
