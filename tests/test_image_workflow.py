"""Statically guard image workflow trust boundaries and diagnostic upload scope."""

import shlex
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class ImageWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = yaml.load(
            (ROOT / ".github/workflows/test-image.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        cls.build = yaml.load(
            (ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        cls.job = cls.workflow["jobs"]["test"]
        cls.steps = cls.job["steps"]

    def test_build_targets_trunk_and_develop(self):
        build = yaml.load(
            (ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        self.assertEqual(build["on"]["push"]["branches"], ["trunk", "develop"])
        self.assertEqual(build["on"]["pull_request"]["branches"], ["trunk"])

    def test_build_path_filters_include_build_dependencies(self):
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
        for event in ("push", "pull_request"):
            with self.subTest(event=event):
                self.assertLessEqual(dependencies, set(self.build["on"][event]["paths"]))

    def test_automatic_matrices_cover_both_architectures_but_dispatch_selects_one(self):
        for workflow, job_name in ((self.build, "build"), (self.workflow, "test")):
            with self.subTest(workflow=job_name):
                job = workflow["jobs"][job_name]
                self.assertEqual(job["strategy"]["fail-fast"], "false")
                self.assertEqual(set(job["strategy"]["matrix"]), {"arch"})
                self.assertEqual(
                    " ".join(job["strategy"]["matrix"]["arch"].split()),
                    "${{ fromJSON(github.event_name == 'workflow_dispatch' && "
                    'format(\'["{0}"]\', inputs.arch) || \'["x86_64", "aarch64"]\') }}',
                )
                self.assertEqual(
                    workflow["on"]["workflow_dispatch"]["inputs"]["arch"],
                    {
                        "description": "Native architecture (not a cross-build)"
                        if job_name == "build"
                        else "Native architecture of the image",
                        "default": "x86_64",
                        "type": "choice",
                        "options": ["x86_64", "aarch64"],
                    },
                )
                self.assertNotIn("concurrency", job)
                self.assertIn("${{ matrix.arch }}", job["name"])

    def test_each_matrix_job_uses_native_runner_and_architecture_environment(self):
        for workflow, job_name, variable in (
            (self.build, "build", "BUILD_ARCH"),
            (self.workflow, "test", "IMAGE_ARCH"),
        ):
            with self.subTest(workflow=job_name):
                job = workflow["jobs"][job_name]
                self.assertEqual(
                    job["runs-on"],
                    "${{ matrix.arch == 'aarch64' && 'ubuntu-26.04-arm' || 'ubuntu-26.04' }}",
                )
                self.assertEqual(job["env"][variable], "${{ matrix.arch }}")
                self.assertTrue(
                    any(f'test "$(uname -m)" = "${variable}"' in step.get("run", "") for step in job["steps"])
                )

    def test_build_keeps_default_release_and_manual_version_selection(self):
        self.assertEqual(
            self.build["on"]["workflow_dispatch"]["inputs"]["version"],
            {"description": "Fedora version", "default": "45", "type": "choice", "options": ["45", "44"]},
        )
        job = self.build["jobs"]["build"]
        self.assertEqual(job["env"]["FEDORA_VERSION"], "${{ inputs.version || '45' }}")
        self.assertIn('mise run build "$FEDORA_VERSION" "$BUILD_ARCH"', [step.get("run") for step in job["steps"]])
        self.assertEqual(self.build["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", job)

    def test_build_artifact_and_metadata_names_are_architecture_isolated(self):
        steps = self.build["jobs"]["build"]["steps"]
        package = next(step for step in steps if step.get("id") == "package")
        self.assertIn('images=("output/$BUILD_ARCH/"*.qcow2)', package["run"])
        self.assertIn('artifact="fedora-${FEDORA_VERSION}-${BUILD_ARCH}-${GITHUB_SHA:0:8}"', package["run"])
        uploads = [step["with"] for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
        self.assertEqual(
            [upload["name"] for upload in uploads],
            ["${{ steps.package.outputs.artifact }}", "build-metadata-${{ env.BUILD_ARCH }}-${{ github.sha }}"],
        )

    def test_only_manual_and_completed_trunk_build_triggers(self):
        self.assertEqual(set(self.workflow["on"]), {"workflow_dispatch", "workflow_run"})
        self.assertEqual(
            self.workflow["on"]["workflow_run"],
            {"workflows": ["Build"], "types": ["completed"], "branches": ["trunk"]},
        )
        self.assertNotIn("workflow_call", self.workflow["on"])
        self.assertNotIn("uses", self.job)

    def test_job_requires_manual_dispatch_or_trusted_successful_push(self):
        self.assertEqual(
            " ".join(self.job["if"].split()),
            "github.event_name == 'workflow_dispatch' || "
            "(github.event_name == 'workflow_run' && "
            "github.event.workflow_run.conclusion == 'success' && "
            "github.event.workflow_run.event == 'push' && "
            "github.event.workflow_run.head_branch == 'trunk' && "
            "github.event.workflow_run.head_repository.full_name == github.repository)",
        )

    def test_permissions_remain_read_only_without_job_overrides(self):
        self.assertEqual(self.workflow["permissions"], {"contents": "read", "actions": "read"})
        for job in self.workflow["jobs"].values():
            self.assertNotIn("permissions", job)

    def test_checkout_uses_exact_build_sha_or_manual_dispatch_sha(self):
        checkouts = [step for step in self.steps if step.get("uses", "").startswith("actions/checkout@")]
        self.assertTrue(checkouts)
        for checkout in checkouts:
            self.assertEqual(
                checkout["with"]["ref"],
                "${{ github.event_name == 'workflow_run' && github.event.workflow_run.head_sha || github.sha }}",
            )
            self.assertNotIn("repository", checkout["with"])

    def test_selector_and_download_bind_to_requested_or_triggering_build_run(self):
        selector = next(step for step in self.steps if step.get("id") == "artifact")
        self.assertEqual(selector["env"]["REQUESTED_RUN"], "${{ inputs.run_id || github.event.workflow_run.id }}")
        self.assertEqual(selector["env"]["REQUESTED_ARTIFACT"], "${{ inputs.artifact_name }}")
        self.assertIn("./scripts/select-artifact.cjs", selector["with"]["script"])
        downloads = [step for step in self.steps if step.get("uses", "").startswith("actions/download-artifact@")]
        self.assertTrue(downloads)
        for download in downloads:
            self.assertEqual(download["with"]["repository"], "${{ github.repository }}")
            self.assertEqual(download["with"]["run-id"], "${{ steps.artifact.outputs.run_id }}")
            self.assertEqual(download["with"]["name"], "${{ steps.artifact.outputs.name }}")
            self.assertLess(self.steps.index(selector), self.steps.index(download))

    def test_cleanup_and_failure_upload_declarations_allow_only_snapshot_logs(self):

        self.assertEqual(self.job["defaults"]["run"]["shell"], "bash")
        self.assertFalse(any("VM_LOG_DIR" in step.get("run", "") for step in self.steps))

        molecule = next(step for step in self.steps if step.get("id") == "molecule")
        cleanup = next(step for step in self.steps if step.get("id") == "cleanup")
        for step in (molecule, cleanup):
            self.assertEqual(step["env"]["VM_LOG_DIR"], "${{ runner.temp }}/vm-test-logs")
        self.assertEqual(shlex.split(molecule["run"]), ["mise", "run", "test"])
        cleanup_argv = shlex.split(cleanup["run"])
        self.assertEqual(cleanup_argv[:2], ["uv", "run"])
        self.assertEqual(cleanup_argv[-4:], ["molecule", "destroy", "-s", "qemu"])
        self.assertEqual(cleanup["if"], "always() && steps.molecule.outcome != 'skipped'")
        self.assertNotIn("continue-on-error", molecule)
        self.assertNotIn("continue-on-error", cleanup)
        self.assertLess(self.steps.index(molecule), self.steps.index(cleanup))
        uploads = [step for step in self.steps if step.get("uses", "").startswith("actions/upload-artifact@")]
        self.assertTrue(uploads)
        for upload in uploads:
            self.assertLess(self.steps.index(cleanup), self.steps.index(upload))
            self.assertEqual(upload["if"], "failure()")
            self.assertEqual(
                upload["with"]["path"].splitlines(),
                ["${{ runner.temp }}/vm-test-logs/console.log", "${{ runner.temp }}/vm-test-logs/supervisor.log"],
            )
            self.assertEqual(upload["with"]["name"], "vm-test-logs-${{ env.IMAGE_ARCH }}-${{ github.run_id }}")
            self.assertEqual(upload["with"]["retention-days"], "7")
            self.assertEqual(upload["with"]["if-no-files-found"], "ignore")
            self.assertNotIn("include-hidden-files", upload["with"])


if __name__ == "__main__":
    unittest.main()
