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
        (cls.scan,) = [step for step in cls.steps if "GH_TOKEN" in step.get("env", {})]

    def test_only_trunk_push_weekly_schedule_and_manual_dispatch(self) -> None:
        self.assertEqual(set(self.workflow["on"]), {"push", "schedule", "workflow_dispatch"})
        self.assertEqual(self.workflow["on"]["push"], {"branches": ["trunk"]})
        schedules = self.workflow["on"]["schedule"]
        self.assertTrue(schedules)
        for schedule in schedules:
            self.assertRegex(schedule["cron"], r"^[0-5]?\d\s+(?:[01]?\d|2[0-3])\s+\*\s+\*\s+[0-6]$")
        self.assertEqual(self.workflow["on"]["workflow_dispatch"], {})
        self.assertEqual(set(self.workflow["jobs"]), {"zizmor"})
        self.assertEqual(self.job["if"], "github.ref == 'refs/heads/trunk'")

    def test_read_only_token_and_bounded_execution(self) -> None:
        self.assertEqual(self.workflow["permissions"], {"contents": "read"})
        self.assertNotIn("permissions", self.job)

        self.assertGreater(int(self.job["timeout-minutes"]), 0)
        self.assertLessEqual(int(self.job["timeout-minutes"]), 15)
        self.assertEqual(
            self.workflow["concurrency"],
            {"group": "${{ github.workflow }}-${{ github.ref }}", "cancel-in-progress": "true"},
        )
        self.assertNotIn("continue-on-error", self.job)
        for step in self.steps:
            self.assertNotIn("continue-on-error", step)

    def test_only_approved_actions_and_trusted_checkout(self) -> None:
        actions = [step for step in self.steps if "uses" in step]
        self.assertEqual(
            {step["uses"].partition("@")[0] for step in actions},
            {"actions/checkout", "jdx/mise-action"},
        )
        (checkout,) = [step for step in actions if step["uses"].startswith("actions/checkout@")]
        (install,) = [step for step in actions if step["uses"].startswith("jdx/mise-action@")]
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(checkout["with"]["persist-credentials"], "false")
        self.assertIn("zizmor", install["with"]["install_args"].split())
        self.assertLess(self.steps.index(checkout), self.steps.index(install))
        self.assertLess(self.steps.index(install), self.steps.index(self.scan))
        self.assertNotIn("uses", self.job)
        self.assertNotIn("uses", self.scan)
        self.assertNotIn("run", checkout)
        self.assertNotIn("run", install)

    def test_token_is_scoped_only_to_online_scan(self) -> None:
        self.assertEqual(self.workflow["env"], {"MISE_AUTO_INSTALL": "false"})
        self.assertNotIn("env", self.job)
        for step in self.steps:
            if step is not self.scan:
                self.assertNotIn("GH_TOKEN", step.get("env", {}))
        self.assertEqual(self.scan["env"], {"GH_TOKEN": "${{ github.token }}"})
        self.assertEqual(self.scan["run"], "zizmor .github/workflows")
        self.assertNotIn("if", self.scan)


if __name__ == "__main__":
    unittest.main()
