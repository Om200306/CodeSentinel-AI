import json
import logging
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from pydantic import ValidationError

from app.agents.llm import invoke_structured_with_fallback, parse_and_validate_json
from app.agents.nodes import ai_reviewer, test_generator
from app.agents.token_budget import (
    build_token_batches,
    chunk_file_by_tokens,
    deduplicate_ai_findings,
    deduplicate_optimizations,
    estimate_tokens,
    filter_findings_for_batch,
    invoke_with_retry,
    merge_overall_risk,
)
from app.config import settings
from app.schemas.agent import (
    AIReviewFinding,
    AIReviewResult,
    GeneratedTest,
    OptimizationSuggestion,
    TestGenerationResult,
)


class FakeRateLimitError(Exception):
    def __init__(self, message: str, status_code: int = 429, retry_after: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        headers = {"retry-after": retry_after} if retry_after else {}
        self.response = SimpleNamespace(headers=headers)


class FakeGroqValidationError(Exception):
    def __init__(self, message: str, failed_generation: str | None = None):
        super().__init__(message)
        self.status_code = 400
        self.body = {
            "error": {
                "code": "json_validate_failed",
                "message": "Failed to validate JSON.",
                "failed_generation": failed_generation,
            }
        }


class DualModeFakeLLM:
    """Fake LLM supporting both with_structured_output and raw invoke."""

    def __init__(self, structured_fn, raw_fn=None):
        self._structured_fn = structured_fn
        self._raw_fn = raw_fn
        self.structured_calls = 0
        self.raw_calls = 0

    def with_structured_output(self, schema, *, method=None, strict=None):
        def _invoke(prompt_value):
            self.structured_calls += 1
            return self._structured_fn(prompt_value, schema, method, strict)

        return RunnableLambda(_invoke)

    def invoke(self, messages):
        self.raw_calls += 1
        if self._raw_fn is None:
            return None
        return self._raw_fn(messages)


def test_chunk_file_by_tokens_preserves_line_ranges_and_overlap():
    lines = [f"def fn_{i}(x):\n    return x + {i}\n" for i in range(40)]
    content = "".join(lines)

    chunks = chunk_file_by_tokens(
        {"file_path": "big.py", "language": "Python", "content": content},
        max_chunk_tokens=120,
        overlap_lines=2,
    )

    assert len(chunks) > 2
    assert chunks[0]["start_line"] == 1
    assert chunks[-1]["end_line"] == 80
    assert chunks[0]["total_chunks"] == len(chunks)
    for idx, chunk in enumerate(chunks):
        assert chunk["file_path"] == "big.py"
        assert chunk["start_line"] <= chunk["end_line"]
        assert estimate_tokens(chunk["content"]) <= 120
        if idx > 0:
            assert chunk["start_line"] <= chunks[idx - 1]["end_line"]


def test_build_token_batches_splits_large_repo_and_filters_findings():
    files = [
        {
            "file_path": f"mod_{i}.py",
            "language": "Python",
            "content": f"def f_{i}(x):\n" + ("    x += 1\n" * 40),
        }
        for i in range(6)
    ]
    static_findings = [
        {"file_path": "mod_0.py", "line": 2, "message": "issue 0"},
        {"file_path": "mod_5.py", "line": 5, "message": "issue 5"},
        {"file_path": "other.py", "line": 1, "message": "unrelated"},
    ]

    batches = build_token_batches(files, max_batch_tokens=450, overlap_lines=2)
    assert len(batches) >= 2

    for batch in batches:
        batch_findings = filter_findings_for_batch(static_findings, batch, max_tokens=200)
        batch_paths = {c["file_path"] for c in batch}
        assert all(f["file_path"] in batch_paths for f in batch_findings)


def test_deduplicate_ai_findings_and_merge_risk():
    findings = [
        {
            "category": "bug",
            "severity": "medium",
            "confidence": 0.6,
            "title": "Unchecked None",
            "description": "Value may be None.",
            "file_path": "a.py",
            "line": 10,
            "evidence": "x.strip()",
            "recommendation": "Guard x is not None.",
        },
        {
            "category": "bug",
            "severity": "high",
            "confidence": 0.9,
            "title": "Unchecked None",
            "description": "Value may be None.",
            "file_path": "a.py",
            "line": 10,
            "evidence": "x.strip()",
            "recommendation": "Guard x is not None.",
        },
        {
            # Overlap boundary duplicate with slightly shifted line / same evidence
            "category": "bug",
            "severity": "low",
            "confidence": 0.5,
            "title": "Unchecked None",
            "description": "Value may be None.",
            "file_path": "a.py",
            "line": 11,
            "evidence": "x.strip()",
            "recommendation": "Guard x is not None.",
        },
        {
            "category": "security",
            "severity": "critical",
            "confidence": 0.95,
            "title": "SQL Injection",
            "description": "Unsanitized query.",
            "file_path": "b.py",
            "line": 42,
            "evidence": "cur.execute(f'SELECT {u}')",
            "recommendation": "Use parameterized queries.",
        },
    ]

    deduped = deduplicate_ai_findings(findings)
    assert len(deduped) == 2
    assert deduped[0]["severity"] == "high"
    assert deduped[0]["confidence"] == 0.9
    assert deduped[1]["file_path"] == "b.py"
    assert deduped[1]["line"] == 42

    opts = deduplicate_optimizations([
        {"file_path": "a.py", "title": "Cache result", "explanation": "e1", "suggested_code": None},
        {"file_path": "a.py", "title": "cache result", "explanation": "e2", "suggested_code": None},
    ])
    assert len(opts) == 1
    assert merge_overall_risk(["low", "high", "medium"]) == "high"


def test_invoke_with_retry_handles_rate_limit_backoff():
    attempts = {"count": 0}
    sleeps: list[float] = []

    def _flaky():
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise FakeRateLimitError(
                "Rate limit reached. Please try again in 1.25s",
                status_code=429,
            )
        return "ok"

    result = invoke_with_retry(
        _flaky,
        operation_name="test-call",
        max_retries=3,
        base_delay=0.5,
        max_delay=5.0,
        sleep_fn=sleeps.append,
    )

    assert result == "ok"
    assert attempts["count"] == 3
    assert sleeps == [1.25, 1.25]


def test_ai_review_node_batches_large_repo_and_aggregates_without_duplicates(
    monkeypatch, caplog
):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(settings, "LLM_TPM_LIMIT", 2600)
    monkeypatch.setattr(settings, "LLM_MAX_INPUT_TOKENS", 1100)
    monkeypatch.setattr(settings, "LLM_OUTPUT_TOKEN_RESERVE", 600)

    seen_prompts: list[str] = []

    def _structured(prompt_value, _schema, _method, _strict):
        prompt_text = str(prompt_value)
        seen_prompts.append(prompt_text)
        # Emit an overlapping finding across batches to verify deduplication.
        return AIReviewResult(
            summary=f"Reviewed batch {len(seen_prompts)}.",
            findings=[
                AIReviewFinding(
                    category="bug",
                    severity="medium",
                    confidence=0.8,
                    title="Missing validation",
                    description="Validate input.",
                    file_path="file_0.py",
                    line=3,
                    evidence="return a / b",
                    recommendation="Check b != 0.",
                ),
                AIReviewFinding(
                    category="performance",
                    severity="low",
                    confidence=0.7,
                    title=f"Loop overhead {len(seen_prompts)}",
                    description="Consider comprehension.",
                    file_path=f"file_{len(seen_prompts) - 1}.py",
                    line=10,
                    evidence="for x in items:",
                    recommendation="Optimize loop.",
                ),
            ],
            optimization_suggestions=[
                OptimizationSuggestion(
                    file_path="file_0.py",
                    title="Use guard clause",
                    explanation="Exit early on invalid input.",
                    suggested_code=None,
                )
            ],
            overall_risk="high" if len(seen_prompts) == 2 else "medium",
        )

    fake_llm = DualModeFakeLLM(_structured)
    monkeypatch.setattr(ai_reviewer, "llm", fake_llm)

    files = [
        {
            "file_path": f"file_{i}.py",
            "language": "Python",
            "content": "\n".join(f"def func_{i}_{j}(x): return x + {j}" for j in range(40)),
        }
        for i in range(4)
    ]

    output = ai_reviewer.ai_review_node({
        "files": files,
        "static_findings": [],
        "errors": [],
    })

    assert len(seen_prompts) >= 2
    assert "errors" not in output
    review = output["ai_review"]
    assert review["overall_risk"] == "high"
    # Duplicate "Missing validation" on file_0.py:3 across batches is removed.
    titles = [f["title"] for f in review["findings"]]
    assert titles.count("Missing validation") == 1
    assert len(review["optimization_suggestions"]) == 1
    assert any("est_prompt_tokens=" in rec.message for rec in caplog.records)


def test_ai_review_node_preserves_partial_results_when_one_batch_fails(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TPM_LIMIT", 2600)
    monkeypatch.setattr(settings, "LLM_MAX_INPUT_TOKENS", 1000)
    monkeypatch.setattr(settings, "LLM_OUTPUT_TOKEN_RESERVE", 600)
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 0)

    calls = {"count": 0}

    def _structured(_prompt_value, _schema, _method, _strict):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("Upstream 500 error")
        return AIReviewResult(
            summary="Batch 1 ok.",
            findings=[
                AIReviewFinding(
                    category="bug",
                    severity="low",
                    confidence=0.75,
                    title="Minor issue",
                    description="desc",
                    file_path="file_0.py",
                    line=1,
                    evidence="x = 1",
                    recommendation="fix",
                )
            ],
            optimization_suggestions=[],
            overall_risk="low",
        )

    monkeypatch.setattr(ai_reviewer, "llm", DualModeFakeLLM(_structured))

    files = [
        {
            "file_path": f"file_{i}.py",
            "language": "Python",
            "content": "\n".join(f"x_{j} = {j}" for j in range(50)),
        }
        for i in range(3)
    ]

    output = ai_reviewer.ai_review_node({"files": files, "static_findings": [], "errors": []})

    assert len(output["ai_review"]["findings"]) == 1
    assert any("Upstream 500 error" in err for err in output["errors"])


def test_strict_generated_test_schema_rejects_empty_and_extra_fields():
    with pytest.raises(ValidationError):
        GeneratedTest(
            file_path="app/math.py",
            framework="pytest",
            test_name="   ",
            description="desc",
            test_code="assert True",
        )

    with pytest.raises(ValidationError):
        TestGenerationResult.model_validate({
            "generated_tests": [],
            "unexpected": "value",
        })


def test_parse_and_validate_json_handles_malformed_empty_and_incomplete_outputs():
    # 1. Fenced JSON with trailing comma and preamble prose.
    fenced = (
        "Here is the JSON output:\n```json\n"
        '{"generated_tests": [{"file_path": "a.py", "framework": "pytest", '
        '"test_name": "test_a", "description": "ok", "test_code": "assert True",},]}\n'
        "```"
    )
    parsed, warnings = parse_and_validate_json(fenced, TestGenerationResult)
    assert warnings == []
    assert len(parsed.generated_tests) == 1
    assert parsed.generated_tests[0].test_name == "test_a"

    # 2. Empty response fails explicitly.
    with pytest.raises(ValueError, match="empty"):
        parse_and_validate_json("   \n  ", TestGenerationResult)

    # 3. Incomplete/truncated JSON recovers complete item and surfaces warning.
    truncated = (
        '{"generated_tests": ['
        '{"file_path": "a.py", "framework": "pytest", "test_name": "test_one", '
        '"description": "ok", "test_code": "assert 1 == 1"}, '
        '{"file_path": "a.py", "framework": "pytest", "test_name": "test_two", '
        '"description": "cut off mid'
    )
    partial, warnings = parse_and_validate_json(truncated, TestGenerationResult)
    assert len(partial.generated_tests) == 1
    assert partial.generated_tests[0].test_name == "test_one"
    assert len(warnings) == 1
    assert "truncated" in warnings[0].lower()

    # 4. Partially invalid item preserves valid items and reports error warning.
    mixed = json.dumps({
        "generated_tests": [
            {
                "file_path": "a.py",
                "framework": "pytest",
                "test_name": "test_valid",
                "description": "valid",
                "test_code": "assert 2 == 2",
            },
            {
                "file_path": "a.py",
                "framework": "pytest",
                "test_name": "",
                "description": "invalid empty name",
                "test_code": "assert 3 == 3",
            },
        ]
    })
    recovered, item_warnings = parse_and_validate_json(mixed, TestGenerationResult)
    assert len(recovered.generated_tests) == 1
    assert len(item_warnings) == 1


def test_invoke_structured_with_fallback_recovers_groq_json_validate_failed(caplog):
    caplog.set_level(logging.WARNING)
    failed_payload = json.dumps({
        "generated_tests": [
            {
                "file_path": "calc.py",
                "framework": "pytest",
                "test_name": "test_add",
                "description": "Add test",
                "test_code": "def test_add():\n    assert 1 + 1 == 2",
            }
        ]
    })

    def _raise_validate(*_args):
        raise FakeGroqValidationError(
            "Error code: 400 - json_validate_failed",
            failed_generation=failed_payload,
        )

    fake_llm = DualModeFakeLLM(_raise_validate)
    result, warnings, _usage = invoke_structured_with_fallback(
        fake_llm,
        test_generator._TEST_GEN_PROMPT,
        {"code_context": "[]", "ai_review": "{}"},
        TestGenerationResult,
        operation_name="test-gen-recovery",
    )

    assert len(result.generated_tests) == 1
    assert result.generated_tests[0].test_name == "test_add"
    assert warnings == []
    assert any("json_validate_failed" in rec.message for rec in caplog.records)


def test_invoke_structured_with_fallback_uses_raw_fallback_and_records_failures(
    monkeypatch, caplog
):
    caplog.set_level(logging.WARNING)

    def _raise_validate(*_args):
        raise FakeGroqValidationError(
            "Error code: 400 - json_validate_failed",
            failed_generation="not valid json at all",
        )

    def _raw_fallback(_messages):
        return AIMessage(
            content=json.dumps({
                "generated_tests": [
                    {
                        "file_path": "calc.py",
                        "framework": "pytest",
                        "test_name": "test_mul",
                        "description": "Multiplication test",
                        "test_code": "def test_mul():\n    assert 2 * 3 == 6",
                    }
                ]
            }),
            usage_metadata={"input_tokens": 120, "output_tokens": 45, "total_tokens": 165},
        )

    fake_llm = DualModeFakeLLM(_raise_validate, _raw_fallback)
    monkeypatch.setattr(test_generator, "llm", fake_llm)

    output = test_generator.test_generator_node({
        "files": [
            {"file_path": "calc.py", "language": "Python", "content": "def mul(a, b): return a * b"}
        ],
        "ai_review": {},
        "errors": [],
    })

    assert fake_llm.raw_calls == 1
    assert len(output["generated_tests"]) == 1
    assert output["generated_tests"][0]["test_name"] == "test_mul"
    assert "errors" not in output


def test_test_generator_node_batches_large_repo_and_preserves_batch_errors(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TPM_LIMIT", 2600)
    monkeypatch.setattr(settings, "LLM_MAX_INPUT_TOKENS", 1000)
    monkeypatch.setattr(settings, "LLM_OUTPUT_TOKEN_RESERVE", 600)

    calls = {"count": 0}

    def _structured(_prompt_value, _schema, _method, _strict):
        calls["count"] += 1
        if calls["count"] == 2:
            raise FakeGroqValidationError("json_validate_failed", failed_generation="{bad")
        return TestGenerationResult(
            generated_tests=[
                GeneratedTest(
                    file_path="mod_0.py",
                    framework="pytest",
                    test_name="test_shared",
                    description="Shared test",
                    test_code="def test_shared():\n    assert True",
                )
            ]
        )

    def _raw_bad(_messages):
        return AIMessage(content="totally malformed non-json response")

    monkeypatch.setattr(test_generator, "llm", DualModeFakeLLM(_structured, _raw_bad))

    files = [
        {
            "file_path": f"mod_{i}.py",
            "language": "Python",
            "content": "\n".join(f"def fn_{i}_{j}(): return {j}" for j in range(45)),
        }
        for i in range(3)
    ]

    output = test_generator.test_generator_node({
        "files": files,
        "ai_review": {},
        "errors": [],
    })

    # Batch 1 & 3 succeeded (deduped to 1 unique test); batch 2 error is preserved!
    assert len(output["generated_tests"]) == 1
    assert any("batch 2/" in err for err in output["errors"])


def test_strict_json_schema_validation_for_groq_gpt_oss_20b(monkeypatch):
    """Strict JSON Schema has all properties required, additionalProperties=false, nullable types."""
    from langchain_groq import ChatGroq

    from app.agents.llm import build_strict_json_schema, get_llm, get_structured_llm

    for schema_cls in (AIReviewResult, TestGenerationResult):
        strict_schema = build_strict_json_schema(schema_cls)
        assert strict_schema["title"] == schema_cls.__name__
        assert strict_schema["additionalProperties"] is False
        assert set(strict_schema["required"]) == set(strict_schema["properties"].keys())

    ai_schema = build_strict_json_schema(AIReviewResult)
    finding_schema = ai_schema["properties"]["findings"]["items"]
    # 'title' property on AIReviewFinding must be preserved, while metadata keywords are stripped.
    assert "title" in finding_schema["properties"]
    assert "title" not in finding_schema["properties"]["title"]
    assert finding_schema["properties"]["line"] == {"type": ["integer", "null"]}
    assert finding_schema["properties"]["confidence"] == {"type": "number"}
    assert finding_schema["additionalProperties"] is False
    assert set(finding_schema["required"]) == set(finding_schema["properties"].keys())

    opt_schema = ai_schema["properties"]["optimization_suggestions"]["items"]
    assert "title" in opt_schema["properties"]
    assert opt_schema["properties"]["suggested_code"] == {"type": ["string", "null"]}
    assert opt_schema["additionalProperties"] is False
    assert set(opt_schema["required"]) == set(opt_schema["properties"].keys())

    monkeypatch.setattr(settings, "LLM_PROVIDER", "groq")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-groq-key")
    monkeypatch.setattr(settings, "GROQ_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setattr(settings, "GROQ_INCLUDE_REASONING", False)
    groq_llm = get_llm()
    assert isinstance(groq_llm, ChatGroq)
    assert groq_llm.max_retries == 0
    assert groq_llm.model_kwargs.get("include_reasoning") is False

    structured = get_structured_llm(groq_llm, AIReviewResult)
    resp_format = structured.first.kwargs["response_format"]
    assert resp_format["type"] == "json_schema"
    assert resp_format["json_schema"]["strict"] is True
    assert resp_format["json_schema"]["name"] == "AIReviewResult"


def test_invalid_schema_handling_rejects_unsupported_and_api_400():
    from app.agents.llm import build_strict_json_schema, validate_strict_json_schema

    with pytest.raises(ValueError, match="additionalProperties=false"):
        validate_strict_json_schema({
            "type": "object",
            "properties": {"a": {"type": "string"}},
            "required": ["a"],
            "additionalProperties": True,
        })

    with pytest.raises(ValueError, match="Unsupported strict JSON Schema keyword"):
        validate_strict_json_schema({
            "type": "object",
            "properties": {"score": {"type": "number", "minimum": 0}},
            "required": ["score"],
            "additionalProperties": False,
        })

    with pytest.raises(ValueError, match="non-empty 'properties'"):
        build_strict_json_schema({
            "title": "Freeform",
            "type": "object",
        })

    # API 400 invalid schema rejection does not retry or fall back to raw/json_mode.
    calls = {"structured": 0, "raw": 0}

    class InvalidSchema400(Exception):
        def __init__(self):
            super().__init__("Error code: 400 - Invalid schema for response_format")
            self.status_code = 400

    class FakeWithIncludeRaw:
        def with_structured_output(self, schema, *, method=None, strict=None, include_raw=False):
            def _invoke(_prompt_value):
                calls["structured"] += 1
                raise InvalidSchema400()
            return RunnableLambda(_invoke)

        def invoke(self, _messages):
            calls["raw"] += 1
            return AIMessage(content="{}")

    with pytest.raises(InvalidSchema400):
        invoke_structured_with_fallback(
            FakeWithIncludeRaw(),
            ai_reviewer._AI_REVIEW_PROMPT,
            {"code_context": "[]", "static_findings": "[]"},
            AIReviewResult,
            operation_name="invalid-schema-test",
        )
    assert calls == {"structured": 1, "raw": 0}


def test_empty_and_unexpected_http_200_llm_responses_raise_distinct_errors(caplog):
    from app.agents.llm import (
        LLMEmptyResponseError,
        LLMInvalidJSONError,
        LLMParsingError,
        LLMRefusalError,
        LLMTruncatedResponseError,
    )

    caplog.set_level(logging.INFO)

    class RawBundleLLM:
        def __init__(self, raw_msg, parsed=None, parsing_error=None):
            self.raw_msg = raw_msg
            self.parsed = parsed
            self.parsing_error = parsing_error

        def with_structured_output(self, schema, *, method=None, strict=None, include_raw=False):
            return RunnableLambda(lambda _v: {
                "raw": self.raw_msg,
                "parsed": self.parsed,
                "parsing_error": self.parsing_error,
            })

    # 1. HTTP 200 OK with empty content -> LLMEmptyResponseError + diagnostic log
    empty_msg = AIMessage(
        content="",
        response_metadata={"finish_reason": "stop"},
        usage_metadata={"input_tokens": 100, "output_tokens": 0, "total_tokens": 100},
        additional_kwargs={"reasoning_content": "Internal reasoning"},
    )
    with pytest.raises(LLMEmptyResponseError):
        invoke_structured_with_fallback(
            RawBundleLLM(empty_msg, parsing_error=ValueError("empty")),
            ai_reviewer._AI_REVIEW_PROMPT,
            {"code_context": "[]", "static_findings": "[]"},
            AIReviewResult,
            operation_name="empty-200-test",
        )
    assert any("finish_reason=stop" in rec.message and "has_reasoning=True" in rec.message for rec in caplog.records)

    # 2. Truncated response (finish_reason=length) -> LLMTruncatedResponseError
    trunc_msg = AIMessage(
        content="",
        response_metadata={"finish_reason": "length"},
        usage_metadata={"input_tokens": 100, "output_tokens": 1800, "total_tokens": 1900},
    )
    with pytest.raises(LLMTruncatedResponseError):
        invoke_structured_with_fallback(
            RawBundleLLM(trunc_msg, parsing_error=ValueError("empty")),
            ai_reviewer._AI_REVIEW_PROMPT,
            {"code_context": "[]", "static_findings": "[]"},
            AIReviewResult,
            operation_name="truncated-test",
        )

    # 3. Refusal (finish_reason=content_filter or refusal text) -> LLMRefusalError
    refusal_msg = AIMessage(
        content="I cannot fulfill this request due to safety policies.",
        response_metadata={"finish_reason": "content_filter"},
    )
    with pytest.raises(LLMRefusalError):
        invoke_structured_with_fallback(
            RawBundleLLM(refusal_msg, parsing_error=ValueError("not json")),
            ai_reviewer._AI_REVIEW_PROMPT,
            {"code_context": "[]", "static_findings": "[]"},
            AIReviewResult,
            operation_name="refusal-test",
        )

    # 4. HTTP 200 with unexpected non-JSON prose -> LLMInvalidJSONError
    prose_msg = AIMessage(
        content="Here is my code review in plain English without JSON.",
        response_metadata={"finish_reason": "stop"},
    )
    with pytest.raises(LLMInvalidJSONError):
        invoke_structured_with_fallback(
            RawBundleLLM(prose_msg, parsing_error=ValueError("not json")),
            ai_reviewer._AI_REVIEW_PROMPT,
            {"code_context": "[]", "static_findings": "[]"},
            AIReviewResult,
            operation_name="unexpected-prose-test",
        )

    # 5. Valid JSON missing required schema fields -> LLMParsingError
    bad_shape_msg = AIMessage(
        content=json.dumps({"unexpected_key": []}),
        response_metadata={"finish_reason": "stop"},
    )
    with pytest.raises(LLMParsingError):
        invoke_structured_with_fallback(
            RawBundleLLM(bad_shape_msg, parsed={"unexpected_key": []}),
            ai_reviewer._AI_REVIEW_PROMPT,
            {"code_context": "[]", "static_findings": "[]"},
            AIReviewResult,
            operation_name="bad-shape-test",
        )


def test_http_400_never_retries():
    class BadRequest400(Exception):
        def __init__(self):
            # Include '429' in text to confirm status_code=400 takes precedence and does not retry.
            super().__init__("Bad Request 400: json_validate_failed on line 429")
            self.status_code = 400

    attempts = {"count": 0}
    sleeps: list[float] = []

    def _always_400():
        attempts["count"] += 1
        raise BadRequest400()

    with pytest.raises(BadRequest400):
        invoke_with_retry(
            _always_400,
            operation_name="http-400-no-retry",
            max_retries=3,
            base_delay=1.0,
            max_delay=10.0,
            sleep_fn=sleeps.append,
        )

    assert attempts["count"] == 1
    assert sleeps == []


def test_http_429_exponential_backoff_and_concurrency_limit(monkeypatch):
    import threading
    import time

    from app.agents.token_budget import llm_rate_limiter

    # 1. Exponential backoff when no Retry-After header is present.
    attempts = {"count": 0}
    sleeps: list[float] = []

    def _flaky_429():
        attempts["count"] += 1
        if attempts["count"] < 4:
            raise FakeRateLimitError("Too Many Requests", status_code=429)
        return "ok"

    res = invoke_with_retry(
        _flaky_429,
        operation_name="exp-backoff",
        max_retries=3,
        base_delay=0.5,
        max_delay=1.5,
        sleep_fn=sleeps.append,
    )
    assert res == "ok"
    assert sleeps == [0.5, 1.0, 1.5]

    # 2. Respect Retry-After header over base exponential delay.
    header_sleeps: list[float] = []
    hdr_attempts = {"count": 0}

    def _header_429():
        hdr_attempts["count"] += 1
        if hdr_attempts["count"] == 1:
            raise FakeRateLimitError("Too Many Requests", status_code=429, retry_after="4.0")
        return "ok"

    assert invoke_with_retry(
        _header_429,
        operation_name="retry-after-header",
        max_retries=2,
        base_delay=0.5,
        max_delay=10.0,
        sleep_fn=header_sleeps.append,
    ) == "ok"
    assert header_sleeps == [4.0]

    # 3. Concurrency limited to 1 per worker via LLM_MAX_CONCURRENT_REQUESTS=1.
    monkeypatch.setattr(settings, "LLM_MAX_CONCURRENT_REQUESTS", 1)
    llm_rate_limiter.clear_cooldown()
    active = {"current": 0, "peak": 0}
    lock = threading.Lock()

    def _worker_call():
        with llm_rate_limiter.slot():
            with lock:
                active["current"] += 1
                active["peak"] = max(active["peak"], active["current"])
            time.sleep(0.02)
            with lock:
                active["current"] -= 1

    threads = [threading.Thread(target=_worker_call) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert active["peak"] == 1


def test_nine_batch_ai_review_pipeline_with_partial_failure_and_deduplication(monkeypatch):
    """Simulate a 9-batch repository review: preserves successful batches, deduplicates, marks partial."""
    from app.agents.nodes.report_generator import report_generator_node

    monkeypatch.setattr(settings, "LLM_TPM_LIMIT", 2400)
    monkeypatch.setattr(settings, "LLM_MAX_INPUT_TOKENS", 950)
    monkeypatch.setattr(settings, "LLM_OUTPUT_TOKEN_RESERVE", 500)
    monkeypatch.setattr(settings, "LLM_MAX_RETRIES", 1)

    batch_calls = {"count": 0}

    def _structured(prompt_value, _schema, _method, _strict):
        batch_calls["count"] += 1
        idx = batch_calls["count"]
        # Batch 4 fails permanently with HTTP 400 (not retried -> only 1 attempt for batch 4).
        if idx == 4:
            exc = Exception("400 Bad Request")
            exc.status_code = 400
            raise exc
        return AIReviewResult(
            summary=f"Batch {idx} reviewed.",
            findings=[
                AIReviewFinding(
                    category="security",
                    severity="high",
                    confidence=0.9,
                    title="Hardcoded secret",
                    description="Secret literal detected.",
                    file_path="mod_0.py",
                    line=12,
                    evidence="API_KEY = 'abc'",
                    recommendation="Use env vars.",
                ),
                AIReviewFinding(
                    category="bug",
                    severity="medium",
                    confidence=0.8,
                    title=f"Issue in batch {idx}",
                    description="Null check missing.",
                    file_path=f"mod_{idx - 1}.py",
                    line=5 + idx,
                    evidence="val.strip()",
                    recommendation="Check val is not None.",
                ),
            ],
            optimization_suggestions=[],
            overall_risk="high",
        )

    monkeypatch.setattr(ai_reviewer, "llm", DualModeFakeLLM(_structured))

    files = [
        {
            "file_path": f"mod_{i}.py",
            "language": "Python",
            "content": "\n".join(f"def fn_{i}_{j}(x): return x + {j}" for j in range(38)),
        }
        for i in range(9)
    ]

    ai_out = ai_reviewer.ai_review_node({
        "files": files,
        "static_findings": [],
        "errors": [],
    })

    assert batch_calls["count"] >= 9
    # Successful batches preserved, overlapping 'Hardcoded secret' deduplicated to 1.
    titles = [f["title"] for f in ai_out["ai_review"]["findings"]]
    assert titles.count("Hardcoded secret") == 1
    assert any(
        f["file_path"] == "mod_0.py" and f["line"] == 12
        for f in ai_out["ai_review"]["findings"]
    )
    assert any("batch 4/" in err for err in ai_out["errors"])

    report_out = report_generator_node({
        "files": files,
        "static_findings": [],
        "security_findings": [],
        "bug_findings": [],
        "quality_findings": [],
        "ai_review": ai_out["ai_review"],
        "generated_tests": [],
        "test_execution_results": {},
        "errors": ai_out["errors"],
    })
    report = report_out["report"]
    assert report["status"] == "partial"
    assert report["ai_review_status"] == "partial"
    assert report["total_findings"] == len(ai_out["ai_review"]["findings"])
