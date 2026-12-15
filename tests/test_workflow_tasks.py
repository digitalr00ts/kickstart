"""Check opt-in contributor task wiring without building or launching guests."""

import pytest

from test_tasks import dispatch, task_env  # noqa: F401 -- Reuse isolated task-dispatch fixtures.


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
    ],
)
def test_opt_in_tasks_forward_arguments(dispatch, task, arguments, expected):  # noqa: F811 -- Pytest fixture.
    result, calls = dispatch(task, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [expected]
