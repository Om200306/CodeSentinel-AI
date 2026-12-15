from langchain_core.runnables import RunnableLambda
from langchain_groq import ChatGroq

from app.agents.llm import get_structured_llm
from app.agents.nodes import ai_reviewer, test_generator
from app.schemas.agent import (
    AIReviewFinding,
    AIReviewResult,
    GeneratedTest,
    TestGenerationResult,
)


class FakeStructuredLLM:
    """Fake chat model returning a preconfigured structured result."""

    def __init__(self, response):
        self.response = response
        self.received_schema = None
        self.received_method = None

    def with_structured_output(self, schema, *, method=None):
        self.received_schema = schema
        self.received_method = method

        def _invoke(_prompt_value):
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

        return RunnableLambda(_invoke)


class MinimalFakeStructuredLLM:
    """Fake chat model whose with_structured_output accepts only schema."""

    def __init__(self, response):
        self.response = response
        self.received_schema = None

    def with_structured_output(self, schema):
        self.received_schema = schema
        return RunnableLambda(lambda _prompt_value: self.response)


def test_test_generator_node_returns_generated_tests(monkeypatch):
    expected = TestGenerationResult(
        generated_tests=[
            GeneratedTest(
                file_path="app/math.py",
                framework="pytest",
                test_name="test_add_numbers",
                description="Tests addition of positive integers.",
                test_code="def test_add_numbers():\n    assert add(1, 2) == 3",
            )
        ]
    )
    fake_llm = FakeStructuredLLM(expected)
    monkeypatch.setattr(test_generator, "llm", fake_llm)

    state = {
        "files": [
            {
                "file_path": "app/math.py",
                "language": "python",
                "content": "def add(a, b):\n    return a + b\n",
            }
        ],
        "ai_review": {"summary": "Looks good", "findings": []},
        "errors": [],
    }

    output = test_generator.test_generator_node(state)

    assert fake_llm.received_schema is TestGenerationResult
    assert fake_llm.received_method == "json_schema"
    assert "errors" not in output
    assert output == {
        "generated_tests": [
            {
                "file_path": "app/math.py",
                "framework": "pytest",
                "test_name": "test_add_numbers",
                "description": "Tests addition of positive integers.",
                "test_code": "def test_add_numbers():\n    assert add(1, 2) == 3",
            }
        ]
    }


def test_test_generator_node_handles_empty_structured_output(monkeypatch):
    fake_llm = FakeStructuredLLM(None)
    monkeypatch.setattr(test_generator, "llm", fake_llm)

    state = {
        "files": [
            {
                "file_path": "app/math.py",
                "language": "python",
                "content": "def add(a, b):\n    return a + b\n",
            }
        ],
        "ai_review": {},
        "errors": ["prior error"],
    }

    output = test_generator.test_generator_node(state)

    assert output["generated_tests"] == []
    assert output["errors"] == [
        "prior error",
        "Test generation failed: LLM returned empty structured output",
    ]


def test_ai_review_node_returns_structured_review(monkeypatch):
    expected = AIReviewResult(
        summary="One medium issue found.",
        findings=[
            AIReviewFinding(
                category="bug",
                severity="medium",
                confidence=0.9,
                title="Division by zero",
                description="Denominator is not validated.",
                file_path="app/math.py",
                line=2,
                evidence="return a / b",
                recommendation="Check b != 0 before dividing.",
            )
        ],
        optimization_suggestions=[],
        overall_risk="medium",
    )
    fake_llm = FakeStructuredLLM(expected)
    monkeypatch.setattr(ai_reviewer, "llm", fake_llm)

    state = {
        "files": [
            {
                "file_path": "app/math.py",
                "language": "python",
                "content": "def div(a, b):\n    return a / b\n",
            }
        ],
        "static_findings": [],
        "errors": [],
    }

    output = ai_reviewer.ai_review_node(state)

    assert fake_llm.received_schema is AIReviewResult
    assert fake_llm.received_method == "json_schema"
    assert "errors" not in output
    assert output["ai_review"] == expected.model_dump()


def test_ai_review_node_handles_empty_structured_output(monkeypatch):
    fake_llm = FakeStructuredLLM(None)
    monkeypatch.setattr(ai_reviewer, "llm", fake_llm)

    state = {
        "files": [
            {
                "file_path": "app/math.py",
                "language": "python",
                "content": "def div(a, b):\n    return a / b\n",
            }
        ],
        "static_findings": [],
        "errors": [],
    }

    output = ai_reviewer.ai_review_node(state)

    assert output == {
        "ai_review": {},
        "errors": ["AI review failed: LLM returned empty structured output"],
    }


def test_get_structured_llm_uses_json_schema_without_tool_choice_on_groq():
    groq_llm = ChatGroq(
        groq_api_key="test-key",
        model="openai/gpt-oss-20b",
        temperature=0.2,
    )

    structured = get_structured_llm(groq_llm, TestGenerationResult)
    bound_kwargs = structured.first.kwargs

    assert bound_kwargs["response_format"]["type"] == "json_schema"
    assert (
        bound_kwargs["response_format"]["json_schema"]["name"]
        == "TestGenerationResult"
    )
    assert "tools" not in bound_kwargs
    assert "tool_choice" not in bound_kwargs


def test_get_structured_llm_falls_back_when_method_unsupported():
    expected = TestGenerationResult(generated_tests=[])
    fake_llm = MinimalFakeStructuredLLM(expected)

    structured = get_structured_llm(fake_llm, TestGenerationResult)

    assert fake_llm.received_schema is TestGenerationResult
    assert structured.invoke("prompt") == expected



def test_test_generator_node_normalizes_escaped_newlines_and_fences(monkeypatch):
    expected = TestGenerationResult(
        generated_tests=[
            GeneratedTest(
                file_path="calculator.py",
                framework="pytest",
                test_name="test_add",
                description="Tests addition.",
                test_code="def test_add():\\n    assert add(2, 3) == 5\\n",
            ),
            GeneratedTest(
                file_path="calculator.py",
                framework="pytest",
                test_name="test_add_fenced",
                description="Tests fenced code.",
                test_code="```python\ndef test_add_fenced():\n    assert add(0, 0) == 0\n```",
            ),
            GeneratedTest(
                file_path="calculator.js",
                framework="Jest",
                test_name="test_js_add",
                description="Tests JS addition.",
                test_code="test('adds', () => {\\n  expect(add(1, 2)).toBe(3);\\n});\\n",
            ),
        ]
    )
    fake_llm = FakeStructuredLLM(expected)
    monkeypatch.setattr(test_generator, "llm", fake_llm)

    state = {
        "files": [
            {
                "file_path": "calculator.py",
                "language": "python",
                "content": "def add(a, b):\n    return a + b\n",
            }
        ],
        "ai_review": {},
        "errors": [],
    }

    output = test_generator.test_generator_node(state)

    assert output["generated_tests"][0]["test_code"] == (
        "def test_add():\n    assert add(2, 3) == 5\n"
    )
    assert output["generated_tests"][1]["test_code"] == (
        "def test_add_fenced():\n    assert add(0, 0) == 0"
    )
    assert output["generated_tests"][2]["test_code"] == (
        "test('adds', () => {\n  expect(add(1, 2)).toBe(3);\n});\n"
    )
