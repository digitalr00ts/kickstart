"""Guard cancellation boundaries for image builds, VM tests and Pages deploys."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def load_workflow(name):
    return yaml.load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_automatic_builds_supersede_only_the_same_source_and_target() -> None:
    workflow = load_workflow("build.yml")
    concurrency = workflow["concurrency"]
    # Workflow scope keeps matrix siblings from superseding one another.
    assert "concurrency" not in workflow["jobs"]["build"]
    assert (
        " ".join(concurrency["group"].split())
        == "${{ format('{0}-{1}-{2}-{3}-{4}-{5}', github.workflow, github.event_name, "
        "github.ref, inputs.arch || 'all', inputs.version || '45', "
        "github.event_name == 'workflow_dispatch' && github.run_id || 'automatic') }}"
    )
    # Unique manual groups also prevent pending dispatches from replacing one another.
    assert concurrency["cancel-in-progress"] == "${{ github.event_name != 'workflow_dispatch' }}"


def test_docs_build_cancellation_cannot_cancel_a_deployment() -> None:
    workflow = load_workflow("docs.yml")
    assert "concurrency" not in workflow
    assert workflow["jobs"]["build"]["concurrency"] == {
        "group": "${{ github.workflow }}-build-${{ github.event.pull_request.number || github.ref }}",
        "cancel-in-progress": "true",
    }
    assert workflow["jobs"]["deploy"]["concurrency"] == {"group": "github-pages", "cancel-in-progress": "false"}


def test_vm_tests_serialize_by_source_and_arch_without_interrupting_cleanup() -> None:
    workflow = load_workflow("test-image.yml")
    concurrency = workflow["concurrency"]
    assert concurrency["cancel-in-progress"] == "false"
    assert (
        " ".join(concurrency["group"].split()) == "${{ format('{0}-{1}-{2}-{3}', github.workflow, "
        "github.event.workflow_run.id || inputs.run_id || github.ref, "
        "inputs.arch || 'all', inputs.artifact_name || 'auto') }}"
    )
    assert "concurrency" not in workflow["jobs"]["test"]
