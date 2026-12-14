"""Guard artifact-deletion privileges against workflow-wide inheritance."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class CleanupWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = yaml.load(
            (ROOT / ".github/workflows/cleanup-artifacts.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )

    def test_only_cleanup_job_can_delete_artifacts(self) -> None:
        workflow = self.workflow
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(workflow["jobs"]["cleanup"]["permissions"], {"contents": "read", "actions": "write"})
        for name, job in workflow["jobs"].items():
            if name != "cleanup":
                self.assertNotEqual(job.get("permissions", {}).get("actions"), "write")

    def test_cleanup_helper_is_awaited_with_actions_context(self) -> None:
        steps = self.workflow["jobs"]["cleanup"]["steps"]
        scripts = [step for step in steps if step.get("uses", "").startswith("actions/github-script@")]
        self.assertEqual(len(scripts), 1)
        self.assertNotIn("if", scripts[0])
        self.assertNotIn("continue-on-error", scripts[0])
        self.assertEqual(
            scripts[0]["with"]["script"].strip(),
            "const cleanup = require('./scripts/artifact-cleanup.cjs');\nawait cleanup({ github, context, core });",
        )

    def test_manual_cleanup_defaults_to_preview_with_optional_retention_override(self) -> None:
        inputs = self.workflow["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["dry_run"]["type"], "boolean")
        self.assertEqual(inputs["dry_run"]["default"], "true")
        self.assertEqual(inputs["retention_days"]["type"], "string")
        self.assertEqual(inputs["retention_days"]["required"], "false")
        self.assertEqual(inputs["retention_days"].get("default", ""), "")
        schedules = self.workflow["on"]["schedule"]
        self.assertTrue(schedules)
        for schedule in schedules:
            self.assertRegex(schedule["cron"], r"^[0-5]?\d\s+(?:[01]?\d|2[0-3])\s+\*\s+\*\s+[0-6]$")


if __name__ == "__main__":
    unittest.main()
