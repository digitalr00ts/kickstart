"""Exercise compatibility wiring and fail-closed checks without a guest or collection downloads."""

import base64
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from molecule.model.schema_v3 import validate

ROOT = Path(__file__).resolve().parents[1]
COMPAT = ROOT / "molecule/compat"


def load(name):
    return yaml.safe_load((COMPAT / name).read_text())


class CompatibilityTests(unittest.TestCase):
    def run_ansible(self, directory, playbook, extra_env=None):
        config = directory / "ansible.cfg"
        config.write_text("[defaults]\nretry_files_enabled = False\nhost_key_checking = False\n")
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
            env={
                **os.environ,
                "ANSIBLE_CONFIG": str(config),
                "ANSIBLE_STDOUT_CALLBACK": "default",
                "ANSIBLE_LOCAL_TEMP": str(directory / "local"),
                "ANSIBLE_REMOTE_TEMP": str(directory / "remote"),
                **(extra_env or {}),
            },
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )

    def test_schema_lifecycle_and_isolated_dependencies(self):
        config = load("molecule.yml")
        self.assertEqual(validate(config), [])
        self.assertFalse(config["dependency"]["enabled"])
        self.assertEqual(config["provisioner"]["env"], {"ANSIBLE_COLLECTIONS_PATH": "${COMPAT_COLLECTIONS_PATH}"})
        self.assertEqual(config["provisioner"]["playbooks"], {"destroy": "../default/destroy.yml"})
        self.assertEqual(
            config["scenario"]["test_sequence"],
            ["destroy", "syntax", "create", "prepare", "converge", "side_effect", "idempotence", "verify", "destroy"],
        )
        argv = load("create.yml")[0]["tasks"][0]["ansible.builtin.command"]["argv"]
        self.assertEqual(argv[-2:], ["start", "--allow-network"])
        self.assertIn("scripts/vm-test.py", argv[1])
        converge = load("converge.yml")[0]
        self.assertFalse(converge["gather_facts"])
        self.assertNotIn("tasks", converge)
        self.assertEqual(len(converge["roles"]), 1)
        self.assertEqual(
            converge["roles"][0],
            {
                "role": "drts.casc.fedora_minimal",
                "fedora_minimal_packages_install": [],
                "fedora_minimal_ssh_port": 22,
                "fedora_minimal_ssh_permit_root_login": False,
                "fedora_minimal_ssh_password_authentication": False,
                "fedora_minimal_ssh_allowed_groups": [],
                "fedora_minimal_services_enabled": ["chronyd", "rsyslog"],
                "fedora_minimal_security_aide_init": True,
                "fedora_minimal_security_apply_kernel_sysctl": True,
            },
        )

    def test_reports_follow_verification_and_snapshot_is_controller_only(self):
        self.assertEqual(load("prepare.yml")[0]["ansible.builtin.import_playbook"], "../default/verify.yml")
        verify = load("verify.yml")
        self.assertEqual(verify[0]["tasks"][0]["ansible.builtin.meta"], "reset_connection")
        self.assertEqual(verify[1]["ansible.builtin.import_playbook"], "../default/verify.yml")
        self.assertEqual(len(verify), 3)
        self.assertEqual(
            [next(key for key in task if key.startswith("ansible.builtin.")) for task in verify[2]["tasks"]],
            ["ansible.builtin.include_tasks", "ansible.builtin.setup", "ansible.builtin.copy"],
        )
        self.assertEqual(verify[2]["tasks"][0]["ansible.builtin.include_tasks"], "verify-outcomes.yml")
        for filename, variable, outcome in (
            ("prepare.yml", "COMPAT_BASE_REPORT", "base_validation"),
            ("verify.yml", "COMPAT_GUEST_REPORT", "verification"),
        ):
            task = load(filename)[-1]["tasks"][-1]
            self.assertEqual(task["delegate_to"], "localhost")
            self.assertFalse(task["become"])
            self.assertEqual(task["ansible.builtin.copy"]["mode"], "0600")
            self.assertIn(variable, task["ansible.builtin.copy"]["dest"])
            self.assertIn(outcome, task["ansible.builtin.copy"]["content"])
        snapshot = load("side_effect.yml")[0]["tasks"]
        self.assertEqual(snapshot[0]["ansible.builtin.stat"]["checksum_algorithm"], "sha256")
        self.assertEqual(snapshot[-1]["delegate_to"], "localhost")
        self.assertEqual(set(snapshot[-1]["ansible.builtin.copy"]), {"dest", "content", "mode"})
        self.assertTrue(
            all(
                next(key for key in task if key.startswith("ansible.builtin."))
                in {"ansible.builtin.stat", "ansible.builtin.assert", "ansible.builtin.copy"}
                for task in snapshot
            )
        )

    def test_independent_access_checks_use_inventory_and_actual_sftp_get(self):
        tasks = load("verify-outcomes.yml")
        checks = [task for task in tasks if task.get("delegate_to") == "localhost"]
        self.assertEqual(len(checks), 2)
        for task in checks:
            argv = task["ansible.builtin.command"]["argv"]
            self.assertIn("ControlMaster=no", argv)
            self.assertIn("ControlPath=none", argv)
            self.assertIn("BatchMode=yes", argv)
            self.assertIn("{{ ansible_private_key_file }}", argv)
            self.assertIn("{{ ansible_port | string }}", argv)
            self.assertIn("admin@127.0.0.1", argv)
            self.assertFalse(task["become"])
            self.assertFalse(task["changed_when"])
        self.assertEqual(checks[1]["ansible.builtin.command"]["stdin"], "get /etc/os-release /dev/null")

    def test_local_access_shims_propagate_ssh_and_sftp_failures(self):
        tasks = [
            task
            for task in load("verify-outcomes.yml")
            if task.get("delegate_to") == "localhost" or task["name"] == "Assert fresh sudo identity"
        ]
        for failed_command in ("none", "ssh", "sftp"):
            with self.subTest(failed_command=failed_command), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                receipt = directory / "sftp.json"
                for command in ("ssh", "sftp"):
                    shim = directory / command
                    shim.write_text(
                        f"#!{sys.executable}\nimport json, sys\nfrom pathlib import Path\n"
                        f"if {command == 'sftp'!r}:\n"
                        f"    Path({str(receipt)!r}).write_text(json.dumps([sys.argv[1:], sys.stdin.read()]))\n"
                        f"print({'root' if command == 'ssh' else ''!r})\n"
                        f"sys.exit({19 if failed_command == command else 0})\n"
                    )
                    shim.chmod(0o700)
                playbook = directory / "access.yml"
                playbook.write_text(
                    yaml.safe_dump(
                        [
                            {
                                "hosts": "localhost",
                                "gather_facts": False,
                                "environment": {"PATH": str(directory)},
                                "vars": {"ansible_port": 2345, "ansible_private_key_file": "/private/key"},
                                "tasks": tasks,
                            }
                        ]
                    )
                )
                result = self.run_ansible(directory, playbook)
                self.assertEqual(result.returncode, 0 if failed_command == "none" else 2, result.stdout + result.stderr)
                self.assertEqual(receipt.exists(), failed_command != "ssh")
                if receipt.exists():
                    argv, stdin = json.loads(receipt.read_text())
                    self.assertIn("2345", argv)
                    self.assertIn("/private/key", argv)
                    self.assertEqual(stdin.strip(), "get /etc/os-release /dev/null")

    def test_imported_base_play_resolves_real_checker_and_failure_blocks_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            receipt = directory / "checker.txt"
            report = directory / "base.json"
            shim = directory / "python3"
            shim.write_text(
                f"#!{sys.executable}\nimport os, sys\nfrom pathlib import Path\n"
                "if len(sys.argv) > 2 and 'sshd' in sys.argv[2]:\n"
                f"    Path({str(receipt)!r}).write_text(sys.argv[2])\n    sys.exit(17)\n"
                f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n"
            )
            shim.chmod(0o700)
            playbook = directory / "import.yml"
            playbook.write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "localhost",
                            "gather_facts": False,
                            "tasks": [{"ansible.builtin.add_host": {"name": "localhost", "groups": "molecule"}}],
                        },
                        {"ansible.builtin.import_playbook": str(COMPAT / "prepare.yml")},
                    ]
                )
            )
            result = self.run_ansible(
                directory,
                playbook,
                {
                    "PATH": f"{directory}:/usr/bin:/bin",
                    "SSH_CONNECTION": "10.0.2.2 45000 10.0.2.15 22",
                    "COMPAT_BASE_REPORT": str(report),
                },
            )
            details = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, details)
            self.assertTrue(receipt.exists(), details)
            self.assertEqual(receipt.read_text(), (ROOT / "molecule/default/verify-security.py").read_text().rstrip())
            self.assertFalse(report.exists(), details)

    def test_real_verify_chain_blocks_success_marker_when_outcomes_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            scenario = directory / "molecule/compat"
            default = directory / "molecule/default"
            scenario.mkdir(parents=True)
            default.mkdir()
            for filename in ("verify.yml", "verify-outcomes.yml"):
                shutil.copyfile(COMPAT / filename, scenario / filename)
            # Stub only the shared guest checks; execute the compatibility chain unchanged.
            (default / "verify.yml").write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "molecule",
                            "gather_facts": False,
                            "tasks": [
                                {
                                    "name": "Supply successful base verification facts",
                                    "ansible.builtin.set_fact": {
                                        "ansible_facts": {
                                            "distribution_version": "45",
                                            "architecture": "aarch64",
                                            "packages": {},
                                        }
                                    },
                                }
                            ],
                        }
                    ]
                )
            )
            playbook = directory / "verify.yml"
            playbook.write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "localhost",
                            "gather_facts": False,
                            "tasks": [{"ansible.builtin.add_host": {"name": "localhost", "groups": "molecule"}}],
                        },
                        {"ansible.builtin.import_playbook": str(scenario / "verify.yml")},
                    ]
                )
            )
            report = directory / "guest.json"
            result = self.run_ansible(directory, playbook, {"COMPAT_GUEST_REPORT": str(report)})
            details = result.stdout + result.stderr
            self.assertEqual(result.returncode, 2, details)
            self.assertIn("TASK [Supply successful base verification facts]", result.stdout)
            self.assertIn("TASK [Assert role packages are installed]", result.stdout)
            self.assertIn("(item=openssh-server)", result.stdout)
            self.assertNotIn("TASK [Write private controller compatibility evidence", result.stdout)
            self.assertFalse(report.exists(), details)

    def test_outcome_assertions_accept_valid_and_reject_invalid_results(self):
        tasks = [task for task in load("verify-outcomes.yml") if "ansible.builtin.assert" in task]
        encoded = lambda text: base64.b64encode(text.encode()).decode()  # noqa: E731
        facts = {
            "packages": {name: [] for name in ["openssh-server", "chrony", "rsyslog", "sudo", "aide", "procps-ng"]},
            "services": {
                name: {"state": "running", "status": "enabled"} for name in ["chronyd.service", "rsyslog.service"]
            },
        }
        variables = {
            "ansible_facts": facts,
            "ansible_host": "127.0.0.1",
            "ansible_user": "admin",
            "ansible_port": 2222,
            "ansible_private_key_file": "/private/test-key",
            "independent_ssh": {"stdout": "root"},
            "core_pattern": {"stdout": "|/bin/false"},
            "hardening_files": {
                "results": [
                    {"content": encoded(text)}
                    for text in [
                        "kernel.core_pattern=|/bin/false\n",
                        "Defaults use_pty\nDefaults env_reset\nDefaults timestamp_timeout=15\n",
                        "* hard core 0\n",
                        "umask 0027\n",
                        "umask 0027\n",
                    ]
                ]
            },
            "protected_paths": {
                "results": [
                    {
                        "stat": {"exists": True, "uid": 0, "gid": 0, "mode": "0755"},
                        "item": {"path": "/etc/ssh", "mode": "0755"},
                    }
                ]
            },
            "private_hostkeys": {"matched": 1, "files": [{"path": "/etc/ssh/key", "uid": 0, "gid": 0, "mode": "0600"}]},
            "aide_after": {"stat": {"isreg": True, "size": 10, "checksum": "a" * 64}},
        }
        invalid = {
            "ansible_host": "192.0.2.1",
            "independent_ssh": {"stdout": "admin"},
            "core_pattern": {"stdout": "core"},
            "private_hostkeys": {"matched": 0, "files": []},
            "aide_after": {"stat": {"isreg": True, "size": 10, "checksum": "b" * 64}},
            "protected_paths": {
                "results": [
                    {
                        "stat": {"exists": True, "uid": 1, "gid": 0, "mode": "0755"},
                        "item": {"path": "/etc/ssh", "mode": "0755"},
                    }
                ]
            },
        }
        bad_services = copy.deepcopy(facts)
        bad_services["services"]["chronyd.service"]["status"] = "disabled"
        cases = [
            ("valid", {}),
            *[(key, {key: value}) for key, value in invalid.items()],
            ("disabled service", {"ansible_facts": bad_services}),
        ]
        for index in range(5):
            bad_files = copy.deepcopy(variables["hardening_files"])
            bad_files["results"][index]["content"] = encoded("wrong")
            cases.append((f"invalid hardening file {index}", {"hardening_files": bad_files}))
        cases.extend(
            [
                ("missing AIDE", {"aide_after": {"stat": {"exists": False}}}),
                (
                    "unsafe host key",
                    {
                        "private_hostkeys": {
                            "matched": 1,
                            "files": [{"path": "/etc/ssh/key", "uid": 0, "gid": 0, "mode": "0644"}],
                        }
                    },
                ),
            ]
        )
        for name, overrides in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                baseline = directory / "aide.sha256"
                baseline.write_text("a" * 64)
                playbook = directory / "assert.yml"
                playbook.write_text(
                    yaml.safe_dump(
                        [
                            {
                                "hosts": "localhost",
                                "gather_facts": False,
                                "vars": {**variables, **overrides},
                                "tasks": tasks,
                            }
                        ]
                    )
                )
                result = self.run_ansible(directory, playbook, {"COMPAT_AIDE_BASELINE": str(baseline)})
                self.assertEqual(result.returncode, 0 if name == "valid" else 2, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
