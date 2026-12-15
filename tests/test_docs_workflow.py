"""Statically guard Pages publishing refs, output scope and permission separation."""

import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workflow():
    return yaml.load((ROOT / ".github/workflows/docs.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.fixture
def build(workflow):
    return workflow["jobs"]["build"]


@pytest.fixture
def deploy(workflow):
    return workflow["jobs"]["deploy"]


@pytest.fixture
def uploads(build):
    return [step for step in build["steps"] if step.get("uses", "").startswith("actions/upload-pages-artifact@")]


def test_publishing_requires_trunk_and_build_dependency(deploy, uploads, workflow) -> None:
    """Require the same trusted ref for artifact upload and deployment."""
    assert set(workflow["on"]) == {"push", "pull_request", "workflow_dispatch"}
    assert workflow["on"]["push"]["branches"] == ["trunk"]
    assert deploy["needs"] == "build"
    assert deploy["if"] == "github.event_name != 'pull_request' && github.ref == 'refs/heads/trunk'"
    assert uploads
    for upload in uploads:
        assert upload["if"] == deploy["if"]


def test_documentation_filters_cover_identical_build_inputs_and_keep_manual_dispatch(workflow) -> None:
    events = workflow["on"]
    assert "workflow_dispatch" in events
    push_paths = events["push"]["paths"]
    assert push_paths == events["pull_request"]["paths"]
    assert {
        "docs/**",
        "zensical.toml",
        "pyproject.toml",
        "uv.lock",
        ".python-version",
        "mise.toml",
        "mise.lock",
        ".github/workflows/docs.yml",
        ".github/workflows/actions.lock",
    } <= set(push_paths)


def test_only_deploy_job_can_publish(build, deploy, workflow) -> None:
    """Keep elevated permissions away from checked-out repository code."""
    assert workflow["permissions"] == {"contents": "read"}
    for name, job in workflow["jobs"].items():
        if name != "deploy":
            assert "permissions" not in job
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    checkouts = [step for step in build["steps"] if step.get("uses", "").startswith("actions/checkout@")]
    assert checkouts
    for checkout in checkouts:
        assert checkout["with"]["persist-credentials"] == "false"
    assert deploy["environment"]["name"] == "github-pages"
    assert deploy["steps"]
    for step in deploy["steps"]:
        assert step.get("uses", "").startswith("actions/deploy-pages@")
        assert "run" not in step


def test_documentation_build_succeeds_before_upload(build, uploads) -> None:
    steps = build["steps"]
    builds = [step for step in steps if step.get("run") == "mise run docs:build"]
    assert len(builds) == 1
    build = builds[0]
    assert "if" not in build
    assert "continue-on-error" not in build
    assert uploads
    for upload in uploads:
        assert steps.index(build) < steps.index(upload)


def test_upload_directory_matches_generated_site(uploads) -> None:
    """Upload the configured build output rather than repository contents."""
    with (ROOT / "zensical.toml").open("rb") as config:
        project = tomllib.load(config)["project"]
    assert uploads
    for upload in uploads:
        assert project["site_dir"] == upload["with"]["path"].rstrip("/")
