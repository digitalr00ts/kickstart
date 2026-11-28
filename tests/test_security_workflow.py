"""Statically guard authenticated workflow scanning and trusted source selection."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class SecurityWorkflowTests(unittest.TestCase):
    """Check workflow declarations, not live GitHub API access or scan results."""

    @classmethod
    def setUpClass(cls) -> None:
        """Preserve expressions and YAML keys such as 'on' as strings."""
        cls.workflow = yaml.load(
            (ROOT / ".github/workflows/security.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        cls.job = cls.workflow["jobs"]["zizmor"]
        cls.steps = cls.job["steps"]

    def test_only_trunk_push_weekly_schedule_and_manual_dispatch(self) -> None:
        self.assertEqual(set(self.workflow["on"]), {"push", "schedule", "workflow_dispatch"})
        self.assertEqual(self.workflow["on"]["push"], {"branches": ["trunk"]})
        self.assertEqual(self.workflow["on"]["schedule"], [{"cron": "17 4 * * 1"}])
        self.assertEqual(self.workflow["on"]["workflow_dispatch"], {})
        self.assertEqual(set(self.workflow["jobs"]), {"zizmor"})
        self.assertEqual(self.job["if"], "github.ref == 'refs/heads/trunk'")

    def test_read_only_token_and_bounded_execution(self) -> None:
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)
        self.assertEqual(self.job["runs-on"], "ubuntu-24.04")
        self.assertGreater(int(self.job["timeout-minutes"]), 0)
        self.assertLessEqual(int(self.job["timeout-minutes"]), 15)
        self.assertEqual(
            self.workflow["concurrency"],
            {"group": "${{ github.workflow }}-${{ github.ref }}", "cancel-in-progress": "true"},
        )
        self.assertNotIn("continue-on-error", self.job)
        for step in self.steps:
            self.assertNotIn("continue-on-error", step)

    def test_only_existing_actions_and_trusted_checkout(self) -> None:
        self.assertEqual(len(self.steps), 3)
        checkout, install, scan = self.steps
        self.assertEqual(checkout["uses"], "actions/checkout@v7.0.1")
        self.assertEqual(
            checkout["with"],
            {"ref": "${{ github.sha }}", "persist-credentials": "false"},
        )
        self.assertEqual(install["uses"], "jdx/mise-action@v5.3.0")
        self.assertEqual(install["with"], {"version": "2026.11.14", "install_args": "zizmor"})
        self.assertNotIn("uses", self.job)
        self.assertNotIn("uses", scan)
        self.assertNotIn("run", checkout)
        self.assertNotIn("run", install)

    def test_token_is_scoped_only_to_online_scan(self) -> None:
        self.assertEqual(self.workflow["env"], {"MISE_AUTO_INSTALL": "false"})
        self.assertNotIn("env", self.job)
        for step in self.steps[:-1]:
            self.assertNotIn("env", step)
        scan = self.steps[-1]
        self.assertEqual(scan["env"], {"GH_TOKEN": "${{ github.token }}"})
        self.assertEqual(scan["run"], "zizmor .github/workflows")
        self.assertNotIn("if", scan)


if __name__ == "__main__":
    unittest.main()
