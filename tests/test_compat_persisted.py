"""Execute persisted-policy Ansible tasks against disposable local configuration files."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

import test_compat_molecule as harness

TASKS = harness.COMPAT / "tasks/verify/persisted.yml"
ARGV = ["/usr/lib/systemd/systemd-sysctl", "--cat-config"]
SYSCTL = "kernel.core_pattern = |/bin/false\n"
LIMITS = "* hard core 0\n"
LIMIT_POLICY = "Invalid PAM core limit policy"


def fixture(sysctl=SYSCTL, limits=LIMITS, *, includes=None, diagnostic="", status=0, missing_directory=False):
    return {
        "sysctl": sysctl,
        "limits": limits,
        "includes": includes or {},
        "diagnostic": diagnostic,
        "status": status,
        "missing_directory": missing_directory,
    }


class PersistedTests(unittest.TestCase):
    run_ansible = harness.CompatibilityTests.run_ansible

    def run_fixtures(self, fixtures):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            tasks = yaml.safe_load(TASKS.read_text())
            tool = directory / "systemd-sysctl"
            log = directory / "calls.jsonl"
            tool.write_text(
                f"#!{sys.executable}\n"
                "import json, os, pathlib, sys\n"
                f"with pathlib.Path({str(log)!r}).open('a') as stream:\n"
                "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                "sys.stdout.write(pathlib.Path(os.environ['SYSCTL_OUTPUT']).read_text())\n"
                "sys.stderr.write('sysctl diagnostic\\n' if os.environ['SYSCTL_RC'] != '0' else '')\n"
                "sys.exit(int(os.environ['SYSCTL_RC']))\n"
            )
            tool.chmod(0o700)
            plays = []
            for index, case in enumerate(fixtures):
                root = directory / str(index)
                root.mkdir()
                output = root / "sysctl-output"
                output.write_text(case["sysctl"])
                main = root / "limits.conf"
                if case["limits"] is not None:
                    main.write_text(case["limits"])
                included = root / "limits.d"
                if not case["missing_directory"]:
                    included.mkdir()
                for name, content in case["includes"].items():
                    path = included / name
                    if content is None:
                        path.symlink_to(root / "missing-target")
                    else:
                        path.write_text(content)
                shared = copy.deepcopy(tasks)
                for task in shared:
                    if "ansible.builtin.command" in task:
                        task["ansible.builtin.command"]["argv"][0] = str(
                            root / "missing-sysctl" if case["status"] is None else tool
                        )
                    if "ansible.builtin.find" in task:
                        task["ansible.builtin.find"]["paths"] = str(included)
                    if "ansible.builtin.slurp" in task:
                        task["loop"] = task["loop"].replace("/etc/security/limits.conf", str(main))
                include = root / "verify.yml"
                include.write_text(yaml.safe_dump(shared))
                valid = not case["diagnostic"]
                plays.extend(
                    [
                        {
                            "name": f"Reset fixture {index} acceptance",
                            "ansible.builtin.set_fact": {"persisted_fixture_passed": False},
                        },
                        {
                            "name": f"Exercise persisted fixture {index}",
                            "environment": {"SYSCTL_OUTPUT": str(output), "SYSCTL_RC": str(case["status"] or 0)},
                            "block": [
                                {
                                    "name": "Execute actual persisted tasks",
                                    "ansible.builtin.include_tasks": str(include),
                                },
                                {
                                    "name": "Record acceptance",
                                    "ansible.builtin.set_fact": {"persisted_fixture_passed": True},
                                },
                                {
                                    "name": "Require main and lexically sorted includes",
                                    "ansible.builtin.assert": {
                                        "that": "compat_persisted_limits.results | map(attribute='source') | list == "
                                        + repr(
                                            [
                                                str(main),
                                                *sorted(
                                                    str(included / name)
                                                    for name in case["includes"]
                                                    if name.endswith(".conf")
                                                ),
                                            ]
                                        )
                                    },
                                },
                            ],
                            "rescue": [
                                {
                                    "name": "Require expected rejection diagnostic",
                                    "ansible.builtin.assert": {
                                        "that": [
                                            "not " + str(valid).lower(),
                                            f"{case['diagnostic']!r} in (ansible_failed_result | string)",
                                        ]
                                    },
                                }
                            ],
                        },
                        {
                            "name": f"Require fixture {index} outcome",
                            "ansible.builtin.assert": {"that": f"persisted_fixture_passed == {str(valid).lower()}"},
                        },
                    ]
                )
            snapshots = {path: path.read_bytes() for path in directory.rglob("*") if path.is_file()}
            playbook = directory / "check.yml"
            playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": plays}]))
            completed = self.run_ansible(directory, playbook)
            details = completed.stdout + completed.stderr
            self.assertEqual(completed.returncode, 0, details)
            self.assertRegex(details, r"changed=0\s+unreachable=0\s+failed=0")
            self.assertRegex(details, rf"rescued={sum(bool(case['diagnostic']) for case in fixtures)}\s")
            calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            self.assertEqual(calls, [ARGV[1:]] * sum(case["status"] is not None for case in fixtures))
            for path, original in snapshots.items():
                self.assertEqual(path.read_bytes(), original, str(path))

    def test_read_only_native_task_contract(self):
        tasks = yaml.safe_load(TASKS.read_text())
        command = tasks[0]
        self.assertEqual(command["ansible.builtin.command"], {"argv": ARGV, "expand_argument_vars": False})
        self.assertEqual(command["timeout"], 300)
        self.assertIs(command["changed_when"], False)
        self.assertNotIn("failed_when", command)
        allowed = {"command", "find", "slurp", "assert", "set_fact"}
        for task in tasks:
            modules = [key for key in task if key.startswith("ansible.builtin.")]
            self.assertEqual(len(modules), 1)
            self.assertIn(modules[0].removeprefix("ansible.builtin."), allowed)
        self.assertEqual(sum("ansible.builtin.command" in task for task in tasks), 1)
        read = next(task for task in tasks if "ansible.builtin.slurp" in task)
        self.assertIn("/etc/security/limits.conf", read["loop"])
        find = next(task["ansible.builtin.find"] for task in tasks if "ansible.builtin.find" in task)
        self.assertEqual(find["paths"], "/etc/security/limits.d")
        self.assertEqual(find["patterns"], "*.conf")

    def test_final_precedence_comments_and_wildcard_dash(self):
        self.run_fixtures(
            [
                fixture(),
                fixture(
                    " # /usr/lib/sysctl.d/50-default.conf\n kernel.core_pattern = vendor\n"
                    " ; ignored core_pattern invalid\n# core_pattern malformed\n\n"
                    "# /etc/sysctl.d/99-hardening.conf\n -kernel/core_pattern\t=  |/bin/false  \n",
                    " # core hard core unlimited\n\n* - core 0 # rationale\nroot soft core 0\n"
                    "@admins hard core 0\n* hard nofile 1024\n",
                    includes={"90-last.conf": "root - core 0\n", "10-first.conf": "* soft core 0\n"},
                ),
                fixture(
                    SYSCTL + "kernel.core_pattern = vendor\n", diagnostic="Conflicting final persisted core_pattern"
                ),
                fixture("kernel.core_pattern = vendor\n" + SYSCTL),
                fixture(limits="* soft core 0\n", includes={"50-core.conf": "* hard core 0\n"}),
            ]
        )

    def test_missing_sysctl_and_repeated_invocation_reset(self):
        self.run_fixtures(
            [
                fixture(),
                fixture("", diagnostic="Missing persisted core_pattern"),
                fixture(
                    " # kernel.core_pattern = |/bin/false\n; core_pattern\n",
                    diagnostic="Missing persisted core_pattern",
                ),
                fixture("kernel.other = 0\n", diagnostic="Missing persisted core_pattern"),
                fixture(),
                fixture(limits="", diagnostic="Missing wildcard hard core limit"),
            ]
        )

    def test_malformed_and_nonexact_sysctl_values(self):
        malformed = [
            "kernel.core_pattern |/bin/false",
            "other.core_pattern = |/bin/false",
            "prefix kernel.core_pattern = |/bin/false",
            "kernel.core_pattern.extra = |/bin/false",
        ]
        self.run_fixtures(
            [
                fixture(line + "\n" + SYSCTL, diagnostic="Unsupported persisted core_pattern syntax")
                for line in malformed
            ]
            + [
                fixture(f"kernel.core_pattern = {value}\n", diagnostic="Conflicting final persisted core_pattern")
                for value in ("", "|/bin/false # comment", "/bin/false", "|/bin/false extra")
            ]
        )

    def test_conflicting_includes_for_every_domain_and_type(self):
        self.run_fixtures(
            [
                fixture(
                    includes={"99-conflict.conf": f"{domain} {kind} core unlimited\n"},
                    diagnostic=LIMIT_POLICY,
                )
                for domain in ("*", "root", "user", "@admins")
                for kind in ("hard", "soft")
            ]
            + [
                fixture(
                    includes={"10-conflict.conf": "root - core 1\n", "99-good.conf": LIMITS},
                    diagnostic=LIMIT_POLICY,
                ),
                fixture(limits="root hard core 1\n", includes={"99-good.conf": LIMITS}, diagnostic=LIMIT_POLICY),
            ]
        )

    def test_pam_case_folding_and_no_limit_exemptions(self):
        self.run_fixtures(
            [
                fixture(limits="* HARD CORE 0\n"),
                fixture(limits="* - CoRe 0\n"),
                fixture(limits="* HaRd CoRe 0\nUser SoFt cOrE 0\n@Admins - CORE 0\n"),
                fixture(limits="*\tHaRd\tCoRe\t0 # CORE unlimited\n# CORE\nUser hard nofile 1024\n"),
            ]
            + [
                fixture(
                    includes={"99-override.conf": f"otheruser HARD {item} unlimited\n"},
                    diagnostic=LIMIT_POLICY,
                )
                for item in ("CORE", "CoRe")
            ]
            + [
                fixture(limits=exemption + LIMITS, diagnostic=LIMIT_POLICY)
                for exemption in ("otheruser -\n", "@admins - # exemption\n", "otheruser -suffix\n", "CORE -\n")
            ]
            + [
                fixture(
                    includes={"99-exempt.conf": "otheruser -\n"},
                    diagnostic=LIMIT_POLICY,
                ),
            ]
        )

    def test_malformed_limits_and_missing_wildcard(self):
        self.run_fixtures(
            [
                fixture(limits=LIMITS + line + "\n", diagnostic=LIMIT_POLICY)
                for line in (
                    "core",
                    "* core hard 0",
                    "* hard core",
                    "* hard core 0 extra",
                    "* invalid core 0",
                    "* hard core 00",
                    "CoRe",
                    "* CoRe HaRd 0",
                    "* HaRd CoRe",
                    "* HaRd CoRe 0 extra",
                    "* INVALID CoRe 0",
                    "* HaRd CoRe 00",
                    "CoRe hard nofile 0",
                    "* hard nofile CoRe",
                )
            ]
            + [
                fixture(limits=value, diagnostic="Missing wildcard hard core limit")
                for value in ("# * hard core 0\n", "* soft core 0\n", "root hard core 0\n", "@admins - core 0\n")
            ]
        )

    def test_file_boundaries_without_final_newlines(self):
        self.run_fixtures(
            [
                fixture(
                    limits="* HaRd CoRe 0",
                    includes={"10-first.conf": "User SoFt CORE 0", "99-last.conf": "@Admins - core 0"},
                ),
                fixture(
                    limits="# no final newline",
                    includes={"10-first.conf": "* - CoRe 0", "99-last.conf": "root hard core 0"},
                ),
                fixture(limits="* soft core 0", includes={"50-core.conf": "* hard core 0"}),
                fixture(limits=LIMITS + "* hard core", includes={"50-value.conf": "0"}, diagnostic=LIMIT_POLICY),
                fixture(
                    limits=LIMITS,
                    includes={"10-record.conf": "* hard core", "99-value.conf": "0"},
                    diagnostic=LIMIT_POLICY,
                ),
                fixture(limits=LIMITS, includes={"50-conflict.conf": "User HaRd CoRe 1"}, diagnostic=LIMIT_POLICY),
            ]
        )

    def test_missing_files_and_failed_enumeration(self):
        self.run_fixtures(
            [
                fixture(limits=None, diagnostic="File not found"),
                fixture(includes={"50-core.conf": None}, diagnostic="File not found"),
                fixture(missing_directory=True, diagnostic="Cannot enumerate persisted core limit files"),
                fixture(status=1, diagnostic="sysctl diagnostic"),
                fixture(status=None, diagnostic="Error executing command"),
                fixture(includes={"ignored.txt": "root hard core unlimited\n", ".hidden.conf": "root hard core 0\n"}),
            ]
        )


if __name__ == "__main__":
    unittest.main()
