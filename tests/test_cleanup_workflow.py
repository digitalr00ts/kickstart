"""Guard artifact-deletion privileges against workflow-wide inheritance."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workflow():
    return yaml.load(
        (ROOT / ".github/workflows/cleanup-artifacts.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )


def test_only_cleanup_job_can_delete_artifacts(workflow) -> None:
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["jobs"]["cleanup"]["permissions"] == {"contents": "read", "actions": "write"}
    for name, job in workflow["jobs"].items():
        if name != "cleanup":
            assert job.get("permissions", {}).get("actions") != "write"


def test_cleanup_helper_is_awaited_with_actions_context(workflow) -> None:
    steps = workflow["jobs"]["cleanup"]["steps"]
    scripts = [step for step in steps if step.get("uses", "").startswith("actions/github-script@")]
    assert len(scripts) == 1
    assert "if" not in scripts[0]
    assert "continue-on-error" not in scripts[0]
    assert (
        scripts[0]["with"]["script"].strip()
        == "const cleanup = require('./scripts/artifact-cleanup.cjs');\nawait cleanup({ github, context, core });"
    )


def test_manual_cleanup_defaults_to_preview_with_optional_retention_override(workflow) -> None:
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert inputs["dry_run"]["type"] == "boolean"
    assert inputs["dry_run"]["default"] == "true"
    assert inputs["retention_days"]["type"] == "string"
    assert inputs["retention_days"]["required"] == "false"
    assert inputs["retention_days"].get("default", "") == ""
    schedules = workflow["on"]["schedule"]
    assert schedules
    for schedule in schedules:
        assert re.search("^[0-5]?\\d\\s+(?:[01]?\\d|2[0-3])\\s+\\*\\s+\\*\\s+[0-6]$", schedule["cron"])
