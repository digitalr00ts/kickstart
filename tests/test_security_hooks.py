"""Guard routine offline workflow audits, including lockfile-only commits."""

import re
import shlex
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class SecurityHookTests(unittest.TestCase):
    """Check hook selection without installing hooks or accessing the network."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8"))
        cls.hook = next(hook for repo in cls.config["repos"] for hook in repo["hooks"] if hook["id"] == "zizmor")

    def test_audit_runs_offline_on_all_workflows_at_commit_time(self) -> None:
        self.assertIn("pre-commit", self.hook.get("stages", ["pre-commit"]))
        command = shlex.split(self.hook["entry"])
        self.assertIn("zizmor", command)
        self.assertIn("--pedantic", command)
        self.assertIn("--offline", command)
        self.assertIn(".github/workflows", command)
        self.assertNotIn("--fix", command)
        self.assertFalse(self.hook["pass_filenames"])

    def test_workflow_and_lockfile_changes_select_the_audit(self) -> None:
        for path in (".github/workflows/ci.yaml", ".github/workflows/build.yml", ".github/workflows/actions.lock"):
            with self.subTest(path=path):
                self.assertIsNone(re.search(self.config["exclude"], path))
                self.assertIsNotNone(re.search(self.hook["files"], path))

    def test_other_lockfiles_remain_excluded(self) -> None:
        for path in ("uv.lock", "mise.lock", "nested/other.lock"):
            with self.subTest(path=path):
                self.assertIsNotNone(re.search(self.config["exclude"], path))
                self.assertIsNone(re.search(self.hook["files"], path))


if __name__ == "__main__":
    unittest.main()
