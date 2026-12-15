"""Exercise Ruff's resolved policy without writing fixtures or starting guests."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEST_LOCATIONS = [
    pytest.param("tests/test_example.py", id="tests"),
    pytest.param(".github/workflows/test_example.py", id="workflows"),
]
RUNTIME_HELPERS = [
    pytest.param("scripts/doctor.py", id="doctor"),
    pytest.param("scripts/vm-test.py", id="vm-test"),
    pytest.param(".github/workflows/extract-image.py", id="extract-image"),
]


@pytest.fixture
def findings():
    ruff = shutil.which("ruff")
    if ruff is None:
        pytest.skip("mise-managed Ruff executable is not installed")

    def check(filename, source):
        result = subprocess.run(  # noqa: S603 -- Resolve installed Ruff; pass fixture source only through stdin.
            [
                ruff,
                "check",
                "--no-cache",
                "--no-fix",
                "--output-format",
                "json",
                "--stdin-filename",
                filename,
                "-",
            ],
            input=source,
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode in (0, 1), result.stderr
        return {finding["code"] for finding in json.loads(result.stdout)}

    return check


@pytest.mark.parametrize("filename", TEST_LOCATIONS)
def test_test_exemptions_apply_to_both_test_locations(findings, filename):
    codes = findings(filename, "def example(value):\n    return value\n")
    assert not {code for code in codes if code.startswith(("ANN", "D"))}, codes


@pytest.mark.parametrize("filename", TEST_LOCATIONS)
def test_stdlib_unittest_assertions_are_rejected(findings, filename):
    source = (
        "import unittest\n\nclass ExampleTests(unittest.TestCase):\n"
        "    def test_example(self):\n        self.assertEqual(1, 1)\n"
        '        with self.assertRaises(ValueError):\n            raise ValueError("Expected failure")\n'
    )
    codes = findings(filename, source)
    assert {"PT009", "PT027"} <= codes, codes


@pytest.mark.parametrize("filename", RUNTIME_HELPERS)
def test_runtime_helpers_keep_annotation_and_docstring_checks(findings, filename):
    codes = findings(filename, "def example(value):\n    return value\n")
    assert {"ANN001", "ANN201", "D103"} <= codes, codes


@pytest.mark.parametrize("filename", RUNTIME_HELPERS)
def test_cli_message_exemptions_do_not_disable_security_checks(findings, filename):
    source = (
        'import subprocess\n\ncommand = ["example"]\n'
        'subprocess.run(command, check=True)\nraise ValueError("Invalid input value")\n'
    )
    codes = findings(filename, source)
    assert not {"TRY003", "EM101", "EM102"} & codes, codes
    assert "S603" in codes
