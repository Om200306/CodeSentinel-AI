import os
import subprocess
import sys
from pathlib import Path

from app.services import test_runner
from app.services.test_runner import (
    PythonDockerTestRunner,
    normalize_python_test_code,
    prepare_python_test_code,
)


def test_runner_executes_generated_test():

    runner = PythonDockerTestRunner()

    files = [
        {
            "file_path": "calculator.py",
            "language": "Python",
            "content": """
def add(a, b):
    return a + b
"""
        }
    ]

    generated_tests = [
        {
            "file_path": "calculator.py",
            "framework": "pytest",
            "test_name": "test_add",
            "description": "Test addition",
            "test_code": """
from calculator import add

def test_add():
    assert add(2, 3) == 5
"""
        }
    ]

    result = runner.run_tests(
        files,
        generated_tests
    )

    assert result["status"] == "passed"
    assert result["exit_code"] == 0



def test_runner_normalizes_escaped_code_and_injects_missing_imports(monkeypatch):
    captured = {}
    real_run = subprocess.run

    def fake_run(command, capture_output, text, timeout, check):
        captured["command"] = command
        mount_arg = command[command.index("--mount") + 1]
        src_part = next(p for p in mount_arg.split(",") if p.startswith("src="))
        workspace = Path(src_part.split("=", 1)[1])

        captured["test_0"] = (workspace / "tests" / "test_generated_0.py").read_text(
            encoding="utf-8"
        )
        captured["test_1"] = (workspace / "tests" / "test_generated_1.py").read_text(
            encoding="utf-8"
        )

        env = os.environ.copy()
        env["PYTHONPATH"] = str(workspace)
        return real_run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
            cwd=workspace,
            env=env,
            capture_output=capture_output,
            text=text,
            timeout=timeout,
            check=check,
        )

    monkeypatch.setattr(test_runner.subprocess, "run", fake_run)

    runner = PythonDockerTestRunner()
    files = [
        {
            "file_path": "calculator.py",
            "language": "Python",
            "content": "def add(a, b):\n    return a + b\n",
        }
    ]
    generated_tests = [
        {
            "file_path": "calculator.py",
            "framework": "pytest",
            "test_name": "test_add",
            "description": "Test addition",
            "test_code": "def test_add():\\n    assert add(2, 3) == 5\\n",
        },
        {
            "file_path": "calculator.py",
            "framework": "pytest",
            "test_name": "test_add_invalid_types",
            "description": "Test invalid types",
            "test_code": (
                "def test_add_invalid_types():\\n"
                "    with pytest.raises(TypeError):\\n"
                "        add(2, '3')\\n"
            ),
        },
    ]

    result = runner.run_tests(files, generated_tests)

    assert result["status"] == "passed"
    assert result["exit_code"] == 0
    assert "PYTHONPATH=/workspace" in captured["command"]
    assert captured["test_0"] == (
        "from calculator import add\n\n"
        "def test_add():\n    assert add(2, 3) == 5\n"
    )
    assert captured["test_1"] == (
        "import pytest\nfrom calculator import add\n\n"
        "def test_add_invalid_types():\n"
        "    with pytest.raises(TypeError):\n"
        "        add(2, '3')\n"
    )


def test_normalize_python_test_code_handles_escaped_quotes_and_strings():
    raw_with_escaped_quotes = (
        'def test_greet():\\n    assert greet(\\"hi\\") == \\"hi\\"\\n'
    )
    assert normalize_python_test_code(raw_with_escaped_quotes) == (
        'def test_greet():\n    assert greet("hi") == "hi"\n'
    )

    valid_with_newline_literal = 'def test_split():\n    assert split("a\\nb") == ["a", "b"]\n'
    assert normalize_python_test_code(valid_with_newline_literal) == valid_with_newline_literal


def test_prepare_python_test_code_respects_future_and_existing_imports():
    code = (
        '"""Generated module docstring."""\n'
        "from __future__ import annotations\n\n"
        "def test_nested(tmp_path):\n"
        "    with pytest.raises(ValueError):\n"
        "        divide(1, 0)\n"
    )
    python_files = [
        {
            "file_path": "app/calc.py",
            "language": "python",
            "content": "def divide(a, b):\n    if b == 0:\n        raise ValueError('zero')\n    return a / b\n",
        }
    ]

    prepared = prepare_python_test_code(code, "app/calc.py", python_files)

    assert prepared == (
        '"""Generated module docstring."""\n'
        "from __future__ import annotations\n"
        "import pytest\n"
        "from app.calc import divide\n\n"
        "def test_nested(tmp_path):\n"
        "    with pytest.raises(ValueError):\n"
        "        divide(1, 0)\n"
    )
