"""Guard the shared runner's isolation and fail-closed fixture handling."""

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from ansible_helpers import expected_outcome, run_ansible


def test_runner_uses_local_unprivileged_inventory_and_isolated_state():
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
        assert result is execute.return_value
        command = execute.call_args.args[0]
        assert command[:3] == [sys.executable, "-c", "from ansible.cli.playbook import main; main()"]
        assert command[3:7] == ["-i", "localhost,", "-c", "local"]
        assert command[7] == "-e"
        assert json.loads(command[8]) == {
            "ansible_python_interpreter": sys.executable,
            "ansible_become": False,
        }
        assert command[9:] == [str(playbook)]
        options = execute.call_args.kwargs
        assert options["cwd"] == directory
        assert options["timeout"] == 30
        assert not options["check"]
        assert options["capture_output"]
        assert options["text"]
        assert options["env"] == {
            "KEEP": "inherited",
            "ANSIBLE_CONFIG": str(directory / "ansible.cfg"),
            "ANSIBLE_STDOUT_CALLBACK": "capture",
            "ANSIBLE_LOCAL_TEMP": str(directory / "local"),
            "ANSIBLE_REMOTE_TEMP": str(directory / "remote"),
        }
        assert "retry_files_enabled = False" in (directory / "ansible.cfg").read_text()


@pytest.mark.ansible
@pytest.mark.parametrize(
    ("fails", "error", "failed_task", "accepted"),
    [
        pytest.param(False, None, None, True, id="expected-success"),
        pytest.param(True, "expected diagnostic", "Fixture probe", True, id="expected-failure"),
        pytest.param(True, None, None, False, id="unexpected-failure"),
        pytest.param(False, "expected diagnostic", None, False, id="unexpected-success"),
        pytest.param(True, "different diagnostic", None, False, id="wrong-diagnostic"),
        pytest.param(True, "expected diagnostic", "Different task", False, id="wrong-task"),
    ],
)
def test_fixture_wrapper_rejects_unexpected_outcomes_and_unrelated_failures(fails, error, failed_task, accepted):
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        probe = {
            "name": "Fixture probe",
            "ansible.builtin.assert": {
                "that": str(not fails).lower(),
                "fail_msg": "expected diagnostic",
            },
        }
        tasks = expected_outcome("Initial success", [{"ansible.builtin.assert": {"that": "true"}}])
        tasks.extend(
            expected_outcome(
                "Outcome fixture",
                [probe],
                error=error,
                failed_task=failed_task,
            )
        )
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
        assert completed.returncode == (0 if accepted else 2), completed.stdout + completed.stderr
