"""Execute native shell policy tasks locally with unprivileged account and PAM shims."""

import json
import shlex
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

import test_compat_molecule as fixtures

TASKS = fixtures.COMPAT / "tasks/verify/shells.yml"
BATCH_SIZE = 4


class ShellTests(unittest.TestCase):
    def setUp(self):
        runner = mock.patch.object(
            fixtures.CompatibilityTests, "run_ansible", wraps=fixtures.CompatibilityTests.run_ansible
        )
        self.ansible_runner = runner.start()
        self.addCleanup(runner.stop)

    def prepare_shells(self, directory, *, accounts=None, outputs=None, startup=None):
        if accounts is None:
            accounts = {
                "admin": ["x", "1000", "1000", "", str(directory / "admin home $literal"), "/bin/bash"],
                "root": ["x", "0", "0", "", str(directory / "root"), "/usr/bin/bash"],
            }
        data = directory / "fixture.json"
        data.write_text(json.dumps({"accounts": accounts, "outputs": outputs or {}, "startup": startup}))
        log = directory / "argv.jsonl"
        bin_dir = directory / "bin"
        bin_dir.mkdir()
        getent = bin_dir / "getent"
        getent.write_text(
            f"#!{sys.executable}\n"
            "import json, sys\n"
            f"data = json.load(open({str(data)!r}))\n"
            "assert sys.argv[1] == 'passwd', sys.argv\n"
            "user = sys.argv[2]\n"
            "if user not in data['accounts']: sys.exit(2)\n"
            "print(':'.join([user, *data['accounts'][user]]))\n"
        )
        getent.chmod(0o755)
        runuser = bin_dir / "runuser"
        runuser.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            f"data = json.load(open({str(data)!r}))\n"
            f"with open({str(log)!r}, 'a') as stream: stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "user, mode = sys.argv[2], sys.argv[-2]\n"
            "if data['startup'] is not None:\n"
            # Isolate startup policy execution from the developer's real login files.
            "    argv = sys.argv[4:-2] + ['--noprofile', '--rcfile', data['startup'], '-ic', sys.argv[-1]]\n"
            "    os.execv(argv[0], argv)\n"
            "output, status = data['outputs'].get(user + ':' + mode, "
            "['0027\\n0\\n' if user == 'admin' else '0027\\n', 0])\n"
            "sys.stdout.write(output)\n"
            "sys.exit(status)\n"
        )
        runuser.chmod(0o755)
        tasks = yaml.safe_load(TASKS.read_text())
        probe = next(task for task in tasks if "ansible.builtin.command" in task)
        self.assertEqual(probe["ansible.builtin.command"]["argv"][0], "/usr/sbin/runuser")
        self.assertEqual(probe["timeout"], 300)
        self.assertFalse(probe["changed_when"])
        probe["ansible.builtin.command"]["argv"][0] = str(runuser)
        taskfile = directory / "shells.yml"
        taskfile.write_text(yaml.safe_dump(tasks))
        return taskfile, bin_dir, log

    def run_shells_batch(self, directory, cases):
        logs = []
        for offset in range(0, len(cases), BATCH_SIZE):
            tasks = [{"ansible.builtin.set_fact": {"shell_fixture_outcomes": []}}]
            expected = []
            for index, case in enumerate(cases[offset : offset + BATCH_SIZE], start=offset):
                fixture_dir = directory / str(index)
                fixture_dir.mkdir()
                options = dict(case)
                failure = options.pop("failure", None)
                taskfile, bin_dir, log = self.prepare_shells(fixture_dir, **options)
                logs.append(log)
                outcome = f"{index}:failed" if failure else f"{index}:passed"
                expected.append(outcome)
                # Registered variables and getent facts survive includes, including rescued failures.
                tasks.append(
                    {
                        "ansible.builtin.set_fact": {
                            "compat_shell_accounts": {},
                            "compat_shell_probes": {},
                            "getent_passwd": {},
                            "shell_fixture_failed": False,
                        }
                    }
                )
                tasks.append(
                    {
                        "name": f"Run shell fixture {index}",
                        "environment": {"PATH": str(bin_dir)},
                        "block": [{"ansible.builtin.include_tasks": str(taskfile)}],
                        "rescue": [
                            {
                                "ansible.builtin.assert": {
                                    "that": [
                                        json.dumps(failure[0] if failure else "unexpected failure")
                                        + " == ansible_failed_task.name",
                                        json.dumps(failure[1] if failure else "unexpected failure")
                                        + " in (ansible_failed_result | to_json)",
                                    ]
                                }
                            },
                            {"ansible.builtin.set_fact": {"shell_fixture_failed": True}},
                        ],
                    }
                )
                tasks.extend(
                    [
                        {
                            "ansible.builtin.assert": {
                                "that": [
                                    "shell_fixture_failed == " + str(bool(failure)).lower(),
                                ]
                            }
                        },
                        {
                            "ansible.builtin.set_fact": {
                                "shell_fixture_outcomes": "{{ shell_fixture_outcomes + "
                                + json.dumps([outcome])
                                + " }}",
                            }
                        },
                    ]
                )
            tasks.append(
                {
                    "ansible.builtin.assert": {
                        "that": [
                            "shell_fixture_outcomes == " + json.dumps(expected),
                            "shell_fixture_outcomes | length == " + str(len(expected)),
                        ]
                    }
                }
            )
            playbook = directory / f"play-{offset}.yml"
            playbook.write_text(yaml.safe_dump([{"hosts": "all", "gather_facts": False, "tasks": tasks}]))
            result = fixtures.CompatibilityTests.run_ansible(
                self, directory, playbook, {"SHELL_POLICY_SENTINEL": "must not reach bash"}
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("changed=0", result.stdout)
            self.assertIn("failed=0", result.stdout)
            self.assertIn(
                "rescued=" + str(sum(bool(case.get("failure")) for case in cases[offset : offset + BATCH_SIZE])),
                result.stdout,
            )
        return [[json.loads(line) for line in log.read_text().splitlines()] if log.exists() else [] for log in logs]

    def test_four_exact_argv_builds_and_no_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (calls,) = self.run_shells_batch(directory, [{}])
            self.assertEqual(self.ansible_runner.call_count, 1)
            expected = []
            for user, home in (("admin", directory / "0/admin home $literal"), ("root", directory / "0/root")):
                expected.extend(
                    [
                        "-u",
                        user,
                        "--",
                        "/usr/bin/env",
                        "-i",
                        f"HOME={home}",
                        f"USER={user}",
                        f"LOGNAME={user}",
                        "PATH=/usr/bin:/bin",
                        "/bin/bash",
                        mode,
                        "umask; ulimit -Hc" if user == "admin" else "umask",
                    ]
                    for mode in ("-ic", "-lic")
                )
            self.assertEqual(calls, expected)

    def test_missing_and_unsupported_accounts_block_all_probes(self):
        cases = []
        for user in ("admin", "root"):
            for invalid in (None, "/bin/sh", "", "relative-home"):
                accounts = {
                    "admin": ["x", "1000", "1000", "", "/home/admin", "/bin/bash"],
                    "root": ["x", "0", "0", "", "/root", "/bin/bash"],
                }
                if invalid is None:
                    del accounts[user]
                elif invalid == "relative-home":
                    accounts[user][4] = invalid
                else:
                    accounts[user][5] = invalid
                cases.append(
                    {
                        "accounts": accounts,
                        "failure": (
                            "Require supported shell policy accounts",
                            "Missing or unsupported shell policy account",
                        ),
                    }
                )
        with tempfile.TemporaryDirectory() as temporary:
            calls = self.run_shells_batch(Path(temporary), cases)
        self.assertEqual(calls, [[]] * 8)
        self.assertEqual(self.ansible_runner.call_count, 2)

    def test_each_probe_rejects_wrong_tokens_and_nonzero_status(self):
        cases = []
        for user in ("admin", "root"):
            for mode in ("-ic", "-lic"):
                good = "0027\n0\n" if user == "admin" else "0027\n"
                for output, status in (
                    (good.replace("0027", "0000"), 0),
                    ("0027\nunlimited\n", 0),
                    ("", 0),
                    ("unexpected\n" + good, 0),
                    (good, 1),
                ):
                    cases.append(
                        {
                            "outputs": {f"{user}:{mode}": [output, status]},
                            "failure": (
                                ("Probe effective interactive Bash policy through PAM", "non-zero return code")
                                if status
                                else (
                                    "Require exact effective shell umask and admin hard core limit",
                                    f"Effective {user} shell umask/core limit differs from policy ({mode})",
                                )
                            ),
                        }
                    )
        with tempfile.TemporaryDirectory() as temporary:
            calls = self.run_shells_batch(Path(temporary), cases)
        self.assertEqual([len(probes) for probes in calls], [4] * 20)
        self.assertEqual(self.ansible_runner.call_count, 5)

    def test_whitespace_separated_tokens_are_accepted(self):
        with tempfile.TemporaryDirectory() as temporary:
            outputs = {
                f"{user}:{mode}": [" \t0027\n\t0\n" if user == "admin" else "\t0027\n", 0]
                for user in ("admin", "root")
                for mode in ("-ic", "-lic")
            }
            (calls,) = self.run_shells_batch(Path(temporary), [{"outputs": outputs}])
            self.assertEqual(len(calls), 4)
            self.assertEqual(self.ansible_runner.call_count, 1)

    def test_actual_bash_startup_rejects_later_and_sourced_overrides(self):
        if not shutil.which("bash") or not Path("/bin/bash").exists():
            self.skipTest("/bin/bash unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            cases = []
            for index, policy in enumerate(("umask 0027\n", "umask 0027; umask 0000\n", "source")):
                directory = Path(temporary) / f"startup-{index}"
                directory.mkdir()
                included = directory / "included"
                included.write_text("umask 0000\n")
                startup = directory / "bashrc"
                startup.write_text(
                    (f"umask 0027\n. {shlex.quote(str(included))}\n" if policy == "source" else policy)
                    + "ulimit -Hc 0\n"
                    + '[[ -z ${SHELL_POLICY_SENTINEL+x} && $USER == "$LOGNAME" '
                    + "&& $HOME == /* && $PATH == /usr/bin:/bin ]] || exit 99\n"
                )
                case = {"startup": str(startup)}
                if policy != "umask 0027\n":
                    case["failure"] = (
                        "Require exact effective shell umask and admin hard core limit",
                        "Effective admin shell umask/core limit differs",
                    )
                cases.append(case)
            calls = self.run_shells_batch(Path(temporary), cases)
            self.assertEqual([len(probes) for probes in calls], [4] * 3)
            self.assertEqual(self.ansible_runner.call_count, 1)


if __name__ == "__main__":
    unittest.main()
