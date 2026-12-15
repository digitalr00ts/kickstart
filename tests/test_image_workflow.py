"""Statically guard image workflow trust boundaries and diagnostic upload scope."""

import shlex
import subprocess
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workflow():
    return yaml.load((ROOT / ".github/workflows/test-image.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.fixture
def build():
    return yaml.load((ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.fixture
def job(workflow):
    return workflow["jobs"]["test"]


@pytest.fixture
def steps(job):
    return job["steps"]


def test_build_targets_trunk_and_develop():
    build = yaml.load((ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert build["on"]["push"]["branches"] == ["trunk", "develop"]
    assert build["on"]["pull_request"]["branches"] == ["trunk"]


@pytest.mark.parametrize("event", ["push", "pull_request"], ids=["push", "pull-request"])
def test_build_path_filters_include_build_dependencies(build, event):
    dependencies = {
        "kiwi/**",
        "scripts/build.sh",
        "scripts/build-linux.sh",
        "scripts/export-image.sh",
        "pyproject.toml",
        "uv.lock",
        "mise.toml",
        "mise.lock",
        ".github/workflows/build.yml",
    }
    assert dependencies <= set(build["on"][event]["paths"])


@pytest.mark.parametrize(
    ("workflow_name", "job_name"), [("build.yml", "build"), ("test-image.yml", "test")], ids=["build", "test-image"]
)
def test_automatic_matrices_cover_both_architectures_but_dispatch_selects_one(workflow_name, job_name):
    workflow = yaml.load(
        (ROOT / ".github/workflows" / workflow_name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    job = workflow["jobs"][job_name]
    assert job["strategy"]["fail-fast"] == "false"
    assert set(job["strategy"]["matrix"]) == {"arch"}
    assert (
        " ".join(job["strategy"]["matrix"]["arch"].split())
        == "${{ fromJSON(github.event_name == 'workflow_dispatch' && "
        'format(\'["{0}"]\', inputs.arch) || \'["x86_64", "aarch64"]\') }}'
    )
    selection = workflow["on"]["workflow_dispatch"]["inputs"]["arch"]
    assert selection["default"] == "x86_64"
    assert selection["type"] == "choice"
    assert Counter(selection["options"]) == Counter(["x86_64", "aarch64"])
    assert "${{ matrix.arch }}" in job["name"]


@pytest.mark.parametrize(
    ("workflow_name", "job_name", "variable"),
    [("build.yml", "build", "BUILD_ARCH"), ("test-image.yml", "test", "IMAGE_ARCH")],
    ids=["build", "test-image"],
)
def test_each_matrix_job_uses_native_runner_and_architecture_environment(workflow_name, job_name, variable):
    workflow = yaml.load(
        (ROOT / ".github/workflows" / workflow_name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    job = workflow["jobs"][job_name]
    assert job["runs-on"] == "${{ matrix.arch == 'aarch64' && 'ubuntu-26.04-arm' || 'ubuntu-26.04' }}"
    assert job["env"][variable] == "${{ matrix.arch }}"
    assert any(f'test "$(uname -m)" = "${variable}"' in step.get("run", "") for step in job["steps"])


def test_build_keeps_default_release_and_manual_version_selection(build):
    selection = build["on"]["workflow_dispatch"]["inputs"]["version"]
    assert selection["default"] == "45"
    assert selection["type"] == "choice"
    assert Counter(selection["options"]) == Counter(["45", "44"])
    assert "inputs.version || '45'" in build["concurrency"]["group"]
    job = build["jobs"]["build"]
    assert job["env"]["FEDORA_VERSION"] == "${{ inputs.version || '45' }}"
    assert 'mise run build "$FEDORA_VERSION" "$BUILD_ARCH"' in [step.get("run") for step in job["steps"]]
    assert build["permissions"] == {"contents": "read"}
    assert "permissions" not in job


def test_build_artifact_and_metadata_names_are_architecture_isolated(build):
    steps = build["jobs"]["build"]["steps"]
    package = next(step for step in steps if step.get("id") == "package")
    assert 'images=("output/$BUILD_ARCH/"*.qcow2)' in package["run"]
    assert 'artifact="fedora-${FEDORA_VERSION}-${BUILD_ARCH}-${GITHUB_SHA:0:8}"' in package["run"]
    uploads = [step["with"] for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert [upload["name"] for upload in uploads] == [
        "${{ steps.package.outputs.artifact }}",
        "build-metadata-${{ env.BUILD_ARCH }}-${{ github.sha }}",
    ]


def test_only_manual_and_completed_trunk_build_triggers(job, workflow):
    assert set(workflow["on"]) == {"workflow_dispatch", "workflow_run"}
    assert workflow["on"]["workflow_run"] == {"workflows": ["Build"], "types": ["completed"], "branches": ["trunk"]}
    assert "workflow_call" not in workflow["on"]
    assert "uses" not in job


def test_job_requires_manual_dispatch_or_trusted_successful_push(job):
    assert (
        " ".join(job["if"].split()) == "github.event_name == 'workflow_dispatch' || "
        "(github.event_name == 'workflow_run' && "
        "github.event.workflow_run.conclusion == 'success' && "
        "github.event.workflow_run.event == 'push' && "
        "github.event.workflow_run.head_branch == 'trunk' && "
        "github.event.workflow_run.head_repository.full_name == github.repository)"
    )


def test_permissions_remain_read_only_without_job_overrides(workflow):
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    for job in workflow["jobs"].values():
        assert "permissions" not in job


def test_checkout_uses_exact_build_sha_or_manual_dispatch_sha(steps):
    checkouts = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    assert checkouts
    for checkout in checkouts:
        assert (
            checkout["with"]["ref"]
            == "${{ github.event_name == 'workflow_run' && github.event.workflow_run.head_sha || github.sha }}"
        )
        assert "repository" not in checkout["with"]


def test_selector_and_download_bind_to_requested_or_triggering_build_run(steps):
    selector = next(step for step in steps if step.get("id") == "artifact")
    assert selector["env"]["REQUESTED_RUN"] == "${{ inputs.run_id || github.event.workflow_run.id }}"
    assert selector["env"]["REQUESTED_ARTIFACT"] == "${{ inputs.artifact_name }}"
    assert "./scripts/select-artifact.cjs" in selector["with"]["script"]
    downloads = [step for step in steps if step.get("uses", "").startswith("actions/download-artifact@")]
    assert downloads
    for download in downloads:
        assert download["with"]["repository"] == "${{ github.repository }}"
        assert download["with"]["run-id"] == "${{ steps.artifact.outputs.run_id }}"
        assert download["with"]["name"] == "${{ steps.artifact.outputs.name }}"
        assert steps.index(selector) < steps.index(download)


@pytest.mark.parametrize(
    ("architecture", "firmware"),
    [
        pytest.param("x86_64", "ovmf", id="x86-64"),
        pytest.param("aarch64", "qemu-efi-aarch64", id="aarch64"),
        pytest.param("unsupported", None, id="reject-unsupported"),
    ],
)
def test_firmware_shell_installs_only_native_package_or_rejects_architecture(steps, tmp_path, architecture, firmware):
    scripts = [step["run"] for step in steps if "apt-get install" in step.get("run", "")]
    assert len(scripts) == 1
    script = scripts[0]
    log = tmp_path / "sudo.calls"
    sudo = tmp_path / "sudo"
    sudo.write_text(
        '#!/bin/bash\nprintf "%s\\0" "$@" >> "$SUDO_LOG"\nprintf "\\0" >> "$SUDO_LOG"\n',
        encoding="utf-8",
    )
    sudo.chmod(0o755)
    # Exclude system binaries from PATH so neither sudo nor apt can reach the host.
    result = subprocess.run(  # noqa: S603 -- Execute repository shell with an isolated fake sudo.
        ["/bin/bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=tmp_path,
        env={"PATH": str(tmp_path), "SUDO_LOG": str(log), "IMAGE_ARCH": architecture},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    calls = [call.split("\0") for call in log.read_text(encoding="utf-8").split("\0\0") if call] if log.exists() else []

    if firmware is None:
        assert result.returncode != 0, result.stdout + result.stderr
        assert not calls
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert calls == [
            ["apt-get", "update"],
            ["apt-get", "install", "-y", firmware, "libguestfs-tools", "zstd", "openssh-client"],
        ]


def test_cleanup_and_failure_upload_declarations_allow_only_snapshot_logs(job, steps):
    assert job["defaults"]["run"]["shell"] == "bash"
    assert not any("VM_LOG_DIR" in step.get("run", "") for step in steps)
    molecule = next(step for step in steps if step.get("id") == "molecule")
    cleanup = next(step for step in steps if step.get("id") == "cleanup")
    for step in (molecule, cleanup):
        assert step["env"]["VM_LOG_DIR"] == "${{ runner.temp }}/vm-test-logs"
    assert shlex.split(molecule["run"]) == ["mise", "run", "test"]
    cleanup_argv = shlex.split(cleanup["run"])
    assert cleanup_argv[:2] == ["uv", "run"]
    assert cleanup_argv[-4:] == ["molecule", "destroy", "-s", "qemu"]
    assert cleanup["if"] == "always() && steps.molecule.outcome != 'skipped'"
    assert "continue-on-error" not in molecule
    assert "continue-on-error" not in cleanup
    assert steps.index(molecule) < steps.index(cleanup)
    uploads = [step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert uploads
    for upload in uploads:
        assert steps.index(cleanup) < steps.index(upload)
        assert upload["if"] == "failure()"
        assert upload["with"]["path"].splitlines() == [
            "${{ runner.temp }}/vm-test-logs/console.log",
            "${{ runner.temp }}/vm-test-logs/supervisor.log",
        ]
        assert upload["with"]["name"] == "vm-test-logs-${{ env.IMAGE_ARCH }}-${{ github.run_id }}"
        assert upload["with"]["retention-days"] == "7"
        assert upload["with"]["if-no-files-found"] == "ignore"
        assert "include-hidden-files" not in upload["with"]
