"""Guard artifact-deletion privileges against workflow-wide inheritance."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class CleanupWorkflowTests(unittest.TestCase):
    def test_only_cleanup_job_can_delete_artifacts(self) -> None:
        workflow = yaml.load(
            (ROOT / ".github/workflows/cleanup-artifacts.yml").read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(workflow["jobs"]["cleanup"]["permissions"], {"contents": "read", "actions": "write"})
        for name, job in workflow["jobs"].items():
            if name != "cleanup":
                self.assertNotEqual(job.get("permissions", {}).get("actions"), "write")


if __name__ == "__main__":
    unittest.main()
