"""Validate Molecule contracts against its installed schema, without booting a VM."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import PropertyMock, patch

import yaml
from molecule.config import Config
from molecule.model.schema_v3 import validate

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "molecule/default"


class MoleculeTests(unittest.TestCase):
    def scenarios(self):
        for scenario in ("qemu",):
            path = ROOT / "molecule" / scenario / "molecule.yml"
            yield path, yaml.safe_load(path.read_text())

    def test_boot_wait_is_bounded_and_requires_running_state(self):
        tasks = yaml.safe_load((DEFAULT / "verify-common.yml").read_text())
        (boot_task,) = [
            task for task in tasks if task.get("ansible.builtin.command") == "systemctl is-system-running --wait"
        ]
        self.assertIsInstance(boot_task["timeout"], int)
        self.assertGreater(boot_task["timeout"], 0)
        self.assertLessEqual(boot_task["timeout"], 240)
        (assert_task,) = [task for task in tasks if task.get("name") == "Assert boot, SSH, filesystem and services"]
        for stdout, rc, timeout in [
            ("running", 0, False),
            ("degraded", 1, False),
            ("running", 2, False),
            ("running", 0, True),
        ]:
            with self.subTest(stdout=stdout, rc=rc, timeout=timeout), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                invocation = directory / "invocation"
                stub = directory / "systemctl"
                stub.write_text(
                    "#!/bin/sh\n"
                    f"printf '%s\\n' \"$*\" > {shlex.quote(str(invocation))}\n"
                    f"printf '%s\\n' {shlex.quote(stdout)}\n"
                    + (
                        f"exec {shlex.quote(sys.executable)} -c 'import time; time.sleep(8)'\n"
                        if timeout
                        else f"exit {rc}\n"
                    )
                )
                stub.chmod(0o700)
                events = directory / "events.jsonl"
                (directory / "capture.py").write_text(
                    textwrap.dedent(
                        f"""\
                        import json
                        from ansible.plugins.callback import CallbackBase

                        class CallbackModule(CallbackBase):
                            CALLBACK_VERSION = 2.0
                            CALLBACK_TYPE = 'stdout'
                            CALLBACK_NAME = 'capture'

                            def record(self, result, status):
                                with open({str(events)!r}, 'a') as stream:
                                    stream.write(json.dumps(dict(name=result.task_name,
                                        status=status, result=result._result), default=str) + '\\n')

                            def v2_runner_on_ok(self, result):
                                self.record(result, 'ok')

                            def v2_runner_on_failed(self, result, ignore_errors=False):
                                self.record(result, 'failed')

                            def v2_runner_on_skipped(self, result):
                                self.record(result, 'skipped')

                            def v2_runner_on_unreachable(self, result):
                                self.record(result, 'unreachable')
                        """
                    )
                )
                # Execute the original tasks; shorten only the timeout safety case.
                playbook = directory / "playbook.yml"
                playbook.write_text(
                    yaml.safe_dump(
                        [
                            {
                                "hosts": "localhost",
                                "connection": "local",
                                "gather_facts": False,
                                "become": False,
                                # Only module execution sees the stub-only PATH, not connection setup.
                                "environment": {"PATH": str(directory)},
                                "vars": {
                                    "ansible_python_interpreter": sys.executable,
                                    "ssh_identity": {"stdout": "admin"},
                                    "privileged_identity": {"stdout": "root"},
                                    "failed_services": {"stdout": ""},
                                    "efi_boot": {"stat": {"exists": True}},
                                    "root_filesystem": {"stdout": "btrfs"},
                                    "python_version": {"stdout": "Python 3", "stderr": ""},
                                    "ansible_facts": {
                                        "distribution": "Fedora",
                                        "services": {
                                            name + ".service": {"state": "running"}
                                            for name in ("sshd", "NetworkManager", "firewalld")
                                        },
                                    },
                                },
                                "tasks": [dict(boot_task, timeout=5) if timeout else boot_task, assert_task],
                            }
                        ]
                    )
                )
                config = directory / "ansible.cfg"
                config.write_text("[defaults]\nretry_files_enabled = False\n")
                result = subprocess.run(  # noqa: S603
                    [
                        sys.executable,
                        "-c",
                        "from ansible.cli.playbook import main; main()",
                        "-i",
                        "localhost,",
                        str(playbook),
                    ],
                    cwd=directory,
                    env={
                        **os.environ,
                        "ANSIBLE_CONFIG": str(config),
                        "ANSIBLE_CALLBACK_PLUGINS": str(directory),
                        "ANSIBLE_STDOUT_CALLBACK": "capture",
                        "ANSIBLE_LOCAL_TEMP": str(directory / "local"),
                        "ANSIBLE_REMOTE_TEMP": str(directory / "remote"),
                    },
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertTrue(events.exists(), repr(result))
                recorded = [json.loads(line) for line in events.read_text().splitlines()]
                details = str(recorded) + result.stdout + result.stderr
                self.assertTrue(invocation.exists(), details)
                self.assertEqual(invocation.read_text().strip(), "is-system-running --wait")
                boot_fails = rc == 2 or timeout
                expected = [(boot_task["name"], "failed" if boot_fails else "ok")]
                if not boot_fails:
                    expected.append((assert_task["name"], "ok" if rc == 0 else "failed"))
                self.assertEqual([(event["name"], event["status"]) for event in recorded], expected, details)
                self.assertEqual(result.returncode, 0 if rc == 0 and not timeout else 2, details)
                if timeout:
                    self.assertIn("Timed out", recorded[0]["result"]["msg"], details)
                    self.assertEqual(recorded[0]["result"]["timedout"]["period"], 5, details)
                else:
                    self.assertEqual(recorded[0]["result"]["rc"], rc, details)
                    self.assertEqual(recorded[0]["result"]["stdout"], stdout, details)
                    self.assertFalse(recorded[0]["result"]["changed"], details)

    def test_security_tasks_fail_on_missing_connection_or_checker_failure(self):
        tasks = yaml.safe_load((DEFAULT / "verify-common.yml").read_text())
        security_tasks = [
            task
            for task in tasks
            if task.get("register") == "guest_ssh_connection"
            or "verify-security.py" in str(task.get("ansible.builtin.command", ""))
        ]
        self.assertEqual(len(security_tasks), 2)
        for connection in (None, "10.0.2.2 45678 10.0.2.15 22"):
            with self.subTest(connection=connection), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                receipt = directory / "checker.json"
                # Exercise the original task wiring, but never run the privileged guest checker locally.
                (directory / "verify-security.py").write_text(
                    "import json, sys\n"
                    "from pathlib import Path\n"
                    f"Path({str(receipt)!r}).write_text(json.dumps(sys.argv[1:]))\n"
                    "sys.exit(17)\n"
                )
                (directory / "python3").symlink_to(sys.executable)
                environment = {"PATH": str(directory)}
                if connection is not None:
                    environment["SSH_CONNECTION"] = connection
                playbook = directory / "playbook.yml"
                playbook.write_text(
                    yaml.safe_dump(
                        [
                            {
                                "hosts": "localhost",
                                "connection": "local",
                                "gather_facts": False,
                                "become": False,
                                "environment": environment,
                                "vars": {"ansible_python_interpreter": sys.executable},
                                "tasks": security_tasks,
                            }
                        ]
                    )
                )
                config = directory / "ansible.cfg"
                config.write_text("[defaults]\nretry_files_enabled = False\n")
                env = {key: value for key, value in os.environ.items() if key != "SSH_CONNECTION"}
                result = subprocess.run(  # noqa: S603 -- Local Ansible with temporary checker and no become.
                    [
                        sys.executable,
                        "-c",
                        "from ansible.cli.playbook import main; main()",
                        "-i",
                        "localhost,",
                        str(playbook),
                    ],
                    cwd=directory,
                    env={
                        **env,
                        "ANSIBLE_CONFIG": str(config),
                        "ANSIBLE_STDOUT_CALLBACK": "default",
                        "ANSIBLE_LOCAL_TEMP": str(directory / "local"),
                        "ANSIBLE_REMOTE_TEMP": str(directory / "remote"),
                    },
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                details = result.stdout + result.stderr
                self.assertEqual(result.returncode, 2, details)
                self.assertIn("failed=1", details)
                if connection is None:
                    self.assertFalse(receipt.exists(), details)
                    self.assertIn("SSH_CONNECTION", details)
                else:
                    self.assertTrue(receipt.exists(), details)
                    self.assertEqual(json.loads(receipt.read_text()), [connection])

    def test_selinux_requires_effective_enforcing_mode_without_repair(self):
        tasks = yaml.safe_load((DEFAULT / "verify-common.yml").read_text())
        (read_task,) = [task for task in tasks if "ansible.builtin.slurp" in task]
        self.assertEqual(read_task["ansible.builtin.slurp"], {"src": "/sys/fs/selinux/enforce"})
        (assert_task,) = [
            task for task in tasks if "selinux_enforcement.content" in str(task.get("ansible.builtin.assert", ""))
        ]
        self.assertEqual(read_task["register"], "selinux_enforcement")
        self.assertLess(tasks.index(read_task), tasks.index(assert_task))
        self.assertEqual(
            assert_task["ansible.builtin.assert"]["that"],
            ["selinux_enforcement.content | b64decode | trim == '1'"],
        )
        for task in (read_task, assert_task):
            self.assertFalse({"when", "ignore_errors", "failed_when", "changed_when"} & task.keys())
        for content in ("1\n", "0\n", "enforcing\n", "", None):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                enforce = directory / "enforce"
                if content is not None:
                    enforce.write_text(content)
                invocation = directory / "forbidden-invocations"
                for tool in (
                    "setenforce",
                    "semanage",
                    "restorecon",
                    "setsebool",
                    "getenforce",
                    "sestatus",
                    "dnf",
                    "dnf5",
                    "yum",
                    "rpm",
                    "systemctl",
                ):
                    stub = directory / tool
                    stub.write_text(
                        f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(tool)} >> {shlex.quote(str(invocation))}\nexit 97\n"
                    )
                    stub.chmod(0o700)
                playbook = directory / "playbook.yml"
                playbook.write_text(
                    yaml.safe_dump(
                        [
                            {
                                "hosts": "localhost",
                                "connection": "local",
                                "gather_facts": False,
                                "become": False,
                                "environment": {"PATH": str(directory)},
                                "vars": {"ansible_python_interpreter": sys.executable},
                                # Replace only the sysfs path; execute the real modules and assertion.
                                "tasks": [
                                    dict(read_task, **{"ansible.builtin.slurp": {"src": str(enforce)}}),
                                    assert_task,
                                ],
                            }
                        ]
                    )
                )
                config = directory / "ansible.cfg"
                config.write_text("[defaults]\nretry_files_enabled = False\n")
                result = subprocess.run(  # noqa: S603 -- Local Ansible with temporary input and no become.
                    [
                        sys.executable,
                        "-c",
                        "from ansible.cli.playbook import main; main()",
                        "-i",
                        "localhost,",
                        str(playbook),
                    ],
                    cwd=directory,
                    env={
                        **os.environ,
                        "ANSIBLE_CONFIG": str(config),
                        "ANSIBLE_STDOUT_CALLBACK": "default",
                        "ANSIBLE_LOCAL_TEMP": str(directory / "local"),
                        "ANSIBLE_REMOTE_TEMP": str(directory / "remote"),
                    },
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                details = result.stdout + result.stderr
                self.assertEqual(result.returncode, 0 if content == "1\n" else 2, details)
                self.assertIn("changed=0", details)
                self.assertIn("failed=0" if content == "1\n" else "failed=1", details)
                self.assertIn("skipped=0", details)
                self.assertFalse(invocation.exists(), details)
                if content is None:
                    self.assertIn(read_task["name"], details)
                    self.assertNotIn(assert_task["name"], details)
                    self.assertFalse(enforce.exists(), details)
                else:
                    self.assertIn(assert_task["name"], details)
                    self.assertEqual(enforce.read_text(), content)
                    if content != "1\n":
                        self.assertIn("Effective SELinux mode must be enforcing", details)

    def test_installed_schema_and_default_driver(self):
        for path, config in self.scenarios():
            with self.subTest(scenario=path.parent.name):
                self.assertEqual(validate(config), [])
                self.assertEqual(config["driver"]["name"], "default")
                self.assertTrue(config["driver"]["options"]["managed"])

    def test_lifecycle_reaches_verification_and_finishes_with_cleanup(self):
        for path, config in self.scenarios():
            with self.subTest(scenario=path.parent.name):
                sequence = config["scenario"]["test_sequence"]
                self.assertLess(sequence.index("create"), sequence.index("converge"))
                self.assertLess(sequence.index("converge"), sequence.index("verify"))
                self.assertEqual(sequence[-1], "destroy")
                self.assertFalse(config["dependency"]["enabled"])
                for action in ("create", "converge", "verify", "destroy"):
                    relative = config["provisioner"].get("playbooks", {}).get(action, action + ".yml")
                    self.assertEqual((path.parent / relative).resolve(), (DEFAULT / f"{action}.yml").resolve())
                for action in ("converge", "verify"):
                    (play,) = yaml.safe_load((DEFAULT / f"{action}.yml").read_text())
                    self.assertEqual(play["hosts"], "molecule")
                (verify,) = yaml.safe_load((DEFAULT / "verify.yml").read_text())
                self.assertTrue(
                    any(task.get("ansible.builtin.include_tasks") == "verify-common.yml" for task in verify["tasks"])
                )

    def test_instance_config_populates_actual_driver_inventory(self):
        with tempfile.TemporaryDirectory() as temporary:
            instance_config = Path(temporary) / "instance_config.yml"
            instance_config.write_text(
                json.dumps(
                    [
                        {
                            "instance": "instance",
                            "address": "127.0.0.1",
                            "port": 2345,
                            "user": "admin",
                            "identity_file": str(Path(temporary) / "id_ed25519"),
                        }
                    ]
                )
            )
            for path, _ in self.scenarios():
                with self.subTest(scenario=path.parent.name):
                    config = Config(str(path))
                    with patch.object(
                        type(config.driver),
                        "instance_config",
                        new_callable=PropertyMock,
                        return_value=str(instance_config),
                    ):
                        host = config.provisioner.inventory["molecule"]["hosts"]["instance"]
                    self.assertEqual(host["ansible_host"], "127.0.0.1")
                    self.assertEqual(host["ansible_port"], 2345)
                    self.assertEqual(host["ansible_user"], "admin")
                    self.assertEqual(host["ansible_private_key_file"], str(Path(temporary) / "id_ed25519"))
                    self.assertIn("IdentitiesOnly=yes", host["ansible_ssh_common_args"])

    def test_local_lifecycle_calls_shared_python_runner(self):
        for action, command in [("create", "start"), ("destroy", "destroy")]:
            play = yaml.safe_load((DEFAULT / f"{action}.yml").read_text())[0]
            self.assertEqual(play["hosts"], "localhost")
            self.assertFalse(play["gather_facts"])
            (command_task,) = [task for task in play["tasks"] if "ansible.builtin.command" in task]
            argv = command_task["ansible.builtin.command"]["argv"]
            self.assertEqual(
                argv,
                [
                    "{{ ansible_playbook_python }}",
                    "{{ lookup('env', 'MOLECULE_PROJECT_DIRECTORY') }}/scripts/vm-test.py",
                    command,
                ],
            )

    def test_guest_checks_use_only_approved_read_only_operations(self):
        allowed_modules = {
            "ansible.builtin.assert",
            "ansible.builtin.command",
            "ansible.builtin.include_tasks",
            "ansible.builtin.package_facts",
            "ansible.builtin.service_facts",
            "ansible.builtin.setup",
            "ansible.builtin.slurp",
            "ansible.builtin.stat",
            "ansible.builtin.wait_for_connection",
        }
        allowed_commands = {
            "id -un",
            "systemctl is-system-running --wait",
            "systemctl --failed --no-legend --plain --no-pager",
            "findmnt -n -o FSTYPE /",
            "python3 --version",
            "dnf --version",
        }
        for filename in ("converge.yml", "verify.yml", "verify-common.yml"):
            document = yaml.safe_load((DEFAULT / filename).read_text())
            if filename == "verify-common.yml":
                tasks = document
                (capture,) = [task for task in tasks if task.get("register") == "guest_ssh_connection"]
                (checker,) = [
                    task for task in tasks if "verify-security.py" in str(task.get("ansible.builtin.command", ""))
                ]
                self.assertLess(tasks.index(capture), tasks.index(checker))
                self.assertEqual(
                    checker["ansible.builtin.command"]["argv"][-1], "{{ guest_ssh_connection.stdout | trim }}"
                )
                for required in (capture, checker):
                    self.assertFalse({"when", "ignore_errors", "failed_when"} & required.keys())
            else:
                tasks = []
                for play in document:
                    # Keep this guard scoped to the flat task lists it actually inspects.
                    for section in ("pre_tasks", "post_tasks", "handlers", "roles"):
                        self.assertFalse(play.get(section), f"Unchecked {section} in {filename}")
                    tasks.extend(play["tasks"])
            for task in tasks:
                with self.subTest(file=filename, task=task.get("name")):
                    modules = {key for key in task if "." in key}
                    self.assertEqual(len(modules), 1)
                    self.assertTrue(modules <= allowed_modules, modules)
                    if "ansible.builtin.command" in task:
                        command = task["ansible.builtin.command"]
                        if isinstance(command, dict):
                            argv = command["argv"]
                            self.assertEqual(argv[:2], ["python3", "-c"])
                            if task.get("register") == "guest_ssh_connection":
                                self.assertEqual(argv[2:], ["import os; print(os.environ['SSH_CONNECTION'])"])
                                self.assertFalse(task["become"])
                            else:
                                self.assertEqual(
                                    argv[2:],
                                    [
                                        "{{ lookup('ansible.builtin.file', playbook_dir ~ '/verify-security.py') }}",
                                        "{{ guest_ssh_connection.stdout | trim }}",
                                    ],
                                )
                                self.assertTrue(task["no_log"])
                        else:
                            self.assertIn(command, allowed_commands)
                        self.assertFalse(task["changed_when"])
                    if "ansible.builtin.include_tasks" in task:
                        self.assertEqual(task["ansible.builtin.include_tasks"], "verify-common.yml")


if __name__ == "__main__":
    unittest.main()
