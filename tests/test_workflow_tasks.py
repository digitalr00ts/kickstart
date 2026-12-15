"""Check opt-in contributor task wiring without building or launching guests."""

import tomllib
from pathlib import Path

import pytest

from test_tasks import CHECK_CALLS, dispatch, task_env  # noqa: F401 -- Reuse isolated task-dispatch fixtures.

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("task", "arguments", "expected"),
    [
        pytest.param(
            "clean",
            ["--image", "output/aarch64/image with spaces.qcow2"],
            [
                "uv",
                "run",
                "--no-project",
                "python",
                "scripts/clean.py",
                "--image",
                "output/aarch64/image with spaces.qcow2",
            ],
            id="cleanup-preview",
        ),
        pytest.param(
            "build:named",
            ["45", "aarch64"],
            ["uv", "run", "--no-project", "python", "scripts/build-named.py", "45", "aarch64"],
            id="named-build",
        ),
        pytest.param(
            "check:benchmark",
            ["--label", "warm", "--json"],
            ["uv", "run", "--no-project", "python", "scripts/benchmark-checks.py", "--label", "warm", "--json"],
            id="benchmark",
        ),
        pytest.param(
            "doctor",
            ["--scope", "dev"],
            ["uv", "run", "--no-project", "python", "scripts/doctor.py", "--scope", "dev"],
            id="contributor-diagnostics",
        ),
    ],
)
def test_opt_in_tasks_forward_arguments(dispatch, task, arguments, expected):  # noqa: F811 -- Pytest fixture.
    result, calls = dispatch(task, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [expected]


@pytest.mark.parametrize("failure_index", [None, 0, 4, 5, 6])
def test_validation_stops_on_failure(dispatch, failure_index):  # noqa: F811 -- Pytest fixture.
    expected = [
        *CHECK_CALLS,
        ["prek", "run", "--all-files"],
        ["uv", "run", "--group", "lint", "--frozen", "ansible-lint"],
        ["uv", "run", "--group", "docs", "--frozen", "zensical", "build", "--strict"],
    ]
    failure = expected[failure_index] if failure_index is not None else None
    result, calls = dispatch("validate", fail_call=failure)
    assert (result.returncode == 0) == (failure_index is None), result.stdout + result.stderr
    assert calls == (expected if failure_index is None else expected[: failure_index + 1])


def test_validation_is_explicit_sequential_and_ci_check_is_unchanged():
    with (ROOT / "mise.toml").open("rb") as stream:
        tasks = tomllib.load(stream)["tasks"]
    assert tasks["validate"]["run"] == [
        {"task": "check"},
        {"task": "lint"},
        {"task": "lint:ansible"},
        {"task": "docs:build"},
    ]
    assert tasks["check"]["run"] == [{"task": "check:fast"}, {"task": "check:ansible"}]
    assert tasks["test"]["run"] == "uv run --group test --frozen molecule test -s qemu"
    assert tasks["clean"]["run"] == "uv run --no-project python scripts/clean.py"
