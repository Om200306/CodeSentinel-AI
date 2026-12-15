import hashlib

from pydantic import BaseModel

from app.services.code_parser_service import code_parser_service


class ChunkDraft(BaseModel):
    repository_name: str
    branch: str
    commit_sha: str
    file_path: str
    language: str
    class_name: str | None = None
    function_name: str | None = None
    start_line: int
    end_line: int
    content: str
    content_hash: str


def compute_content_hash(file_path: str, content: str) -> str:
    return hashlib.sha256(f"{file_path}\n{content}".encode()).hexdigest()


class CodeChunker:
    """Split source files into structure-aware chunks preserving symbol & line metadata."""

    def __init__(self, max_chunk_lines: int = 75, overlap_lines: int = 12):
        self.max_chunk_lines = max_chunk_lines
        self.overlap_lines = overlap_lines

    def chunk_file(
        self,
        *,
        repository_name: str,
        branch: str,
        commit_sha: str,
        file_path: str,
        language: str,
        content: str,
    ) -> list[ChunkDraft]:
        lines = content.splitlines()
        if not lines:
            return []

        summary = code_parser_service.parse_file(
            file_path=file_path,
            language=language,
            content=content,
        )

        # Prefer AST symbol boundaries when exact multi-line ranges exist (Python).
        symbol_spans: list[tuple[int, int, str | None, str | None]] = []
        for fn in summary.functions:
            if fn.end_line > fn.start_line:
                symbol_spans.append((fn.start_line, fn.end_line, fn.class_name, fn.name))

        if symbol_spans:
            chunks: list[ChunkDraft] = []
            covered_lines: set[int] = set()
            for start, end, cls_name, fn_name in symbol_spans:
                covered_lines.update(range(start, end + 1))
                chunks.extend(
                    self._window_slice(
                        lines=lines,
                        start_line=start,
                        end_line=end,
                        repository_name=repository_name,
                        branch=branch,
                        commit_sha=commit_sha,
                        file_path=file_path,
                        language=summary.language,
                        class_name=cls_name,
                        function_name=fn_name,
                    )
                )

            # Capture top-level module header/globals not inside functions.
            uncovered = [
                idx for idx in range(1, len(lines) + 1)
                if idx not in covered_lines and lines[idx - 1].strip()
            ]
            if uncovered:
                header_start = uncovered[0]
                header_end = uncovered[-1]
                header_text = "\n".join(lines[idx - 1] for idx in uncovered)
                if header_text.strip():
                    chunks.append(
                        ChunkDraft(
                            repository_name=repository_name,
                            branch=branch,
                            commit_sha=commit_sha,
                            file_path=file_path,
                            language=summary.language,
                            class_name=None,
                            function_name=None,
                            start_line=header_start,
                            end_line=header_end,
                            content=header_text,
                            content_hash=compute_content_hash(file_path, header_text),
                        )
                    )
            return chunks

        # Fallback: line windows annotated with nearest function/class if available.
        return self._window_slice(
            lines=lines,
            start_line=1,
            end_line=len(lines),
            repository_name=repository_name,
            branch=branch,
            commit_sha=commit_sha,
            file_path=file_path,
            language=summary.language,
            class_name=summary.classes[0].name if len(summary.classes) == 1 else None,
            function_name=summary.functions[0].name if len(summary.functions) == 1 else None,
        )

    def _window_slice(
        self,
        *,
        lines: list[str],
        start_line: int,
        end_line: int,
        repository_name: str,
        branch: str,
        commit_sha: str,
        file_path: str,
        language: str,
        class_name: str | None,
        function_name: str | None,
    ) -> list[ChunkDraft]:
        total = end_line - start_line + 1
        if total <= self.max_chunk_lines:
            slice_text = "\n".join(lines[start_line - 1 : end_line])
            if not slice_text.strip():
                return []
            return [
                ChunkDraft(
                    repository_name=repository_name,
                    branch=branch,
                    commit_sha=commit_sha,
                    file_path=file_path,
                    language=language,
                    class_name=class_name,
                    function_name=function_name,
                    start_line=start_line,
                    end_line=end_line,
                    content=slice_text,
                    content_hash=compute_content_hash(file_path, slice_text),
                )
            ]

        chunks: list[ChunkDraft] = []
        step = max(1, self.max_chunk_lines - self.overlap_lines)
        cursor = start_line
        while cursor <= end_line:
            win_end = min(end_line, cursor + self.max_chunk_lines - 1)
            slice_text = "\n".join(lines[cursor - 1 : win_end])
            if slice_text.strip():
                chunks.append(
                    ChunkDraft(
                        repository_name=repository_name,
                        branch=branch,
                        commit_sha=commit_sha,
                        file_path=file_path,
                        language=language,
                        class_name=class_name,
                        function_name=function_name,
                        start_line=cursor,
                        end_line=win_end,
                        content=slice_text,
                        content_hash=compute_content_hash(file_path, slice_text),
                    )
                )
            if win_end == end_line:
                break
            cursor += step
        return chunks


code_chunker = CodeChunker()
