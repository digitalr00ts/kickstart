"""Guard the shared runner's isolation and fail-closed fixture handling."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from ansible_helpers import expected_outcome, run_ansible


class AnsibleHelperTests(unittest.TestCase):
    def test_runner_uses_local_unprivileged_inventory_and_isolated_state(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            playbook = directory / "check.yml"
            with (
                patch.dict("os.environ", {"SSH_CONNECTION": "inherited", "KEEP": "inherited"}, clear=True),
                patch("ansible_helpers.subprocess.run") as execute,
            ):
                result = run_ansible(
                    directory,
                    playbook,
                    {"SSH_CONNECTION": None, "ANSIBLE_STDOUT_CALLBACK": "capture"},
                    timeout=30,
                )
            self.assertIs(result, execute.return_value)
            command = execute.call_args.args[0]
            self.assertEqual(command[:3], [sys.executable, "-c", "from ansible.cli.playbook import main; main()"])
            self.assertEqual(command[3:7], ["-i", "localhost,", "-c", "local"])
            self.assertEqual(command[7], "-e")
            self.assertEqual(
                json.loads(command[8]),
                {
                    "ansible_python_interpreter": sys.executable,
                    "ansible_become": False,
                },
            )
            self.assertEqual(command[9:], [str(playbook)])
            options = execute.call_args.kwargs
            self.assertEqual(options["cwd"], directory)
            self.assertEqual(options["timeout"], 30)
            self.assertFalse(options["check"])
            self.assertTrue(options["capture_output"])
            self.assertTrue(options["text"])
            self.assertEqual(
                options["env"],
                {
                    "KEEP": "inherited",
                    "ANSIBLE_CONFIG": str(directory / "ansible.cfg"),
                    "ANSIBLE_STDOUT_CALLBACK": "capture",
                    "ANSIBLE_LOCAL_TEMP": str(directory / "local"),
                    "ANSIBLE_REMOTE_TEMP": str(directory / "remote"),
                },
            )
            self.assertIn("retry_files_enabled = False", (directory / "ansible.cfg").read_text())

    def test_fixture_wrapper_rejects_unexpected_outcomes_and_unrelated_failures(self):
        for fails, error, failed_task, accepted in (
            (False, None, None, True),
            (True, "expected diagnostic", "Fixture probe", True),
            (True, None, None, False),
            (False, "expected diagnostic", None, False),
            (True, "different diagnostic", None, False),
            (True, "expected diagnostic", "Different task", False),
        ):
            with (
                self.subTest(fails=fails, error=error, failed_task=failed_task),
                tempfile.TemporaryDirectory() as temporary,
            ):
                directory = Path(temporary)
                probe = {
                    "name": "Fixture probe",
                    "ansible.builtin.assert": {
                        "that": str(not fails).lower(),
                        "fail_msg": "expected diagnostic",
                    },
                }
                tasks = expected_outcome(
                    "First fixture",
                    [probe],
                    error=error,
                    failed_task=failed_task,
                )
                # A successful fixture must not inherit the prior fixture's rejection state.
                tasks.extend(expected_outcome("Next fixture", [{"ansible.builtin.assert": {"that": "true"}}]))
                playbook = directory / "check.yml"
                playbook.write_text(
                    yaml.safe_dump(
                        [
                            {
                                "hosts": "localhost",
                                "gather_facts": False,
                                "tasks": tasks,
                            }
                        ]
                    )
                )
                completed = run_ansible(directory, playbook)
                self.assertEqual(completed.returncode, 0 if accepted else 2, completed.stdout + completed.stderr)


if __name__ == "__main__":
    unittest.main()
