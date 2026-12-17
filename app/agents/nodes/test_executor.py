from app.agents.state import CodeReviewState
from app.services.llm.exceptions import is_fatal_cancellation_error
from app.services.test_runner import PythonDockerTestRunner


def test_executor_node(state: CodeReviewState) -> dict:

    runner = PythonDockerTestRunner()

    files = state.get("files", [])
    generated_tests = state.get("generated_tests", [])

    errors = list(state.get("errors", []))

    try:

        result = runner.run_tests(
            files=files,
            generated_tests=generated_tests
        )

    except Exception as exc:
        if is_fatal_cancellation_error(exc):
            raise

        result = {
            "status": "error",
            "reason": str(exc)
        }

        errors.append(
            f"Test execution failed: {exc}"
        )

    return {
        "test_execution_results": result,
        "errors": errors
    }
