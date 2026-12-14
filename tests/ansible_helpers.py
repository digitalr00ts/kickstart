"""Run isolated local Ansible plays and check expected fixture outcomes."""

import json
import os
import subprocess
import sys
from pathlib import Path

COMPAT = Path(__file__).resolve().parents[1] / "molecule/compat"


def run_ansible(directory, playbook, extra_env=None, *, timeout=45):
    config = directory / "ansible.cfg"
    config.write_text("[defaults]\nretry_files_enabled = False\nhost_key_checking = False\n")
    environment = {
        **os.environ,
        "ANSIBLE_CONFIG": str(config),
        "ANSIBLE_STDOUT_CALLBACK": "default",
        "ANSIBLE_LOCAL_TEMP": str(directory / "local"),
        "ANSIBLE_REMOTE_TEMP": str(directory / "remote"),
        **(extra_env or {}),
    }
    return subprocess.run(  # noqa: S603 -- Local-only generated plays, never a real guest.
        [
            sys.executable,
            "-c",
            "from ansible.cli.playbook import main; main()",
            "-i",
            "localhost,",
            "-c",
            "local",
            "-e",
            json.dumps({"ansible_python_interpreter": sys.executable, "ansible_become": False}),
            str(playbook),
        ],
        cwd=directory,
        env={key: value for key, value in environment.items() if value is not None},
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def expected_outcome(name, tasks, *, error=None, failed_task=None, environment=None):
    """Reject unexpected success and failures from the wrong task or diagnostic."""
    conditions = [str(error is not None).lower()]
    if error is not None:
        conditions.append(json.dumps(error) + " in (ansible_failed_result | to_json)")
    if failed_task is not None:
        conditions.append(json.dumps(failed_task) + " == ansible_failed_task.name")
    block = {
        "name": name,
        "block": [*tasks, {"ansible.builtin.set_fact": {"_fixture_passed": True}}],
        "rescue": [{"ansible.builtin.assert": {"that": conditions}}],
    }
    if environment is not None:
        block["environment"] = environment
    return [
        {"ansible.builtin.set_fact": {"_fixture_passed": False}},
        block,
        {
            "name": f"Require outcome: {name}",
            "ansible.builtin.assert": {"that": "_fixture_passed == " + str(error is None).lower()},
        },
    ]
