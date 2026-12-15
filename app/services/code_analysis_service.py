from app.services.analyzers.java_analyzer import semgerpanalyzer
from app.services.analyzers.javascript_analyzer import javascriptanalyzer
from app.services.analyzers.python_analyzer import python_analyzer
from app.services.analyzers.typescript_analyzer import typescriptanalyzer


class CodeAnalyzer:

    def analyze_code(
        self,
        code: str,
        language: str,
        file_path: str,
    ):
        if not isinstance(language, str) or not language.strip():
            raise ValueError("Language is required for code analysis")
        if code is None:
            raise ValueError("Source code content is required for code analysis")

        normalized_language = language.lower()

        if normalized_language == "python":
            findings = python_analyzer.analyze(code, file_path)
        elif normalized_language == "javascript":
            findings = javascriptanalyzer.analyze(code, file_path)
        elif normalized_language == "typescript":
            findings = typescriptanalyzer.analyze(code, file_path)
        elif normalized_language in [
            "java",
            "go",
            "php",
            "rust",
            "ruby",
            "c",
            "c++",
            "c#",
            "kotlin",
        ]:
            findings = semgerpanalyzer.analyze(code, file_path)
        else:
            raise ValueError(f"Unsupported language for analysis: {normalized_language}")

        return {
            "file_path": file_path,
            "language": normalized_language,
            "total_findings": len(findings),
            "findings": findings,
        }


code_analyzer = CodeAnalyzer()
