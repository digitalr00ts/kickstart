"""Guard routine offline workflow audits, including lockfile-only commits."""

import re
import shlex
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config():
    return yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def hook(config):
    return next(hook for repo in config["repos"] for hook in repo["hooks"] if hook["id"] == "zizmor")


def test_audit_runs_offline_on_all_workflows_at_commit_time(hook) -> None:
    assert "pre-commit" in hook.get("stages", ["pre-commit"])
    command = shlex.split(hook["entry"])
    assert "zizmor" in command
    assert "--pedantic" in command
    assert "--offline" in command
    assert ".github/workflows" in command
    assert "--fix" not in command
    assert not hook["pass_filenames"]


@pytest.mark.parametrize(
    "path",
    [".github/workflows/ci.yaml", ".github/workflows/build.yml", ".github/workflows/actions.lock"],
    ids=["ci-yaml", "build-yml", "actions-lock"],
)
def test_workflow_and_lockfile_changes_select_the_audit(config, hook, path) -> None:
    assert re.search(config["exclude"], path) is None
    assert re.search(hook["files"], path) is not None


@pytest.mark.parametrize(
    "path", ["uv.lock", "mise.lock", "nested/other.lock"], ids=["uv-lock", "mise-lock", "nested-lock"]
)
def test_other_lockfiles_remain_excluded(config, hook, path) -> None:
    assert re.search(config["exclude"], path) is not None
    assert re.search(hook["files"], path) is None
