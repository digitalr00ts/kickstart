"""Statically guard authenticated workflow scanning and trusted source selection."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workflow():
    return yaml.load((ROOT / ".github/workflows/security.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.fixture
def job(workflow):
    return workflow["jobs"]["zizmor"]


@pytest.fixture
def steps(job):
    return job["steps"]


@pytest.fixture
def scan(steps):
    (scan,) = [step for step in steps if "GH_TOKEN" in step.get("env", {})]
    return scan


def test_only_trunk_push_weekly_schedule_and_manual_dispatch(job, workflow) -> None:
    assert set(workflow["on"]) == {"push", "schedule", "workflow_dispatch"}
    assert workflow["on"]["push"] == {"branches": ["trunk"]}
    schedules = workflow["on"]["schedule"]
    assert schedules
    for schedule in schedules:
        assert re.search("^[0-5]?\\d\\s+(?:[01]?\\d|2[0-3])\\s+\\*\\s+\\*\\s+[0-6]$", schedule["cron"])
    assert workflow["on"]["workflow_dispatch"] == {}
    assert set(workflow["jobs"]) == {"zizmor"}
    assert job["if"] == "github.ref == 'refs/heads/trunk'"


def test_read_only_token_and_bounded_execution(job, steps, workflow) -> None:
    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in job
    assert int(job["timeout-minutes"]) > 0
    assert int(job["timeout-minutes"]) <= 15
    assert workflow["concurrency"] == {
        "group": "${{ github.workflow }}-${{ github.ref }}",
        "cancel-in-progress": "true",
    }
    assert "continue-on-error" not in job
    for step in steps:
        assert "continue-on-error" not in step


def test_only_approved_actions_and_trusted_checkout(job, scan, steps) -> None:
    actions = [step for step in steps if "uses" in step]
    assert {step["uses"].partition("@")[0] for step in actions} == {"actions/checkout", "jdx/mise-action"}
    (checkout,) = [step for step in actions if step["uses"].startswith("actions/checkout@")]
    (install,) = [step for step in actions if step["uses"].startswith("jdx/mise-action@")]
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert checkout["with"]["persist-credentials"] == "false"
    assert "zizmor" in install["with"]["install_args"].split()
    assert steps.index(checkout) < steps.index(install)
    assert steps.index(install) < steps.index(scan)
    assert "uses" not in job
    assert "uses" not in scan
    assert "run" not in checkout
    assert "run" not in install


def test_token_is_scoped_only_to_online_scan(job, scan, steps, workflow) -> None:
    assert workflow["env"] == {"MISE_AUTO_INSTALL": "false"}
    assert "env" not in job
    for step in steps:
        if step is not scan:
            assert "GH_TOKEN" not in step.get("env", {})
    assert scan["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert scan["run"] == "zizmor .github/workflows"
    assert "if" not in scan
