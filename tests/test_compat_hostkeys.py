"""Execute native host-key verification against isolated, metadata-only fixtures."""

import copy
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import yaml

import test_compat_molecule

VERIFY = Path(__file__).resolve().parents[1] / "molecule/compat/tasks/verify"
BATCH_SIZE = 3


def assertion(*conditions):
    return {"ansible.builtin.assert": {"that": list(conditions)}}


class HostkeyTests(unittest.TestCase):
    @staticmethod
    def make_key(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not a private key; metadata-only fixture\n")
        path.chmod(0o600)
        return path

    def prepare_case(self, directory, kind, value=None):  # noqa: PLR0912, PLR0915 -- Keep fixture permutations explicit.
        directory.mkdir()
        ssh = directory / "ssh"
        ssh.mkdir()
        key = self.make_key(ssh / "ssh_host_ed25519_key")
        custom = self.make_key(directory / "custom" / "key")
        stdout = f"hostkey {key}"
        error = None
        ownership = {"uid": 0, "gid": 0}
        returncode = 0
        repeat = None
        expected_paths = None
        discovery = str(ssh)
        skipped = None
        if kind == "valid":
            custom = self.make_key(directory / "nonstandard path" / "private key")
            stdout = f"port 22\nhostkey {custom}\nhostkey {custom.parent}//./{custom.name}/\n"
        elif kind == "repeat":
            first = self.make_key(directory / "first" / "key")
            stdout = f"hostkey {first}"
            repeat = f"hostkey {custom.parent}//./{custom.name}/"
            expected_paths = [str(custom), str(key)]
        elif kind == "empty":
            stdout = value
            error = "Missing effective HostKey paths"
        elif kind == "sshd":
            returncode = 1
            error = "Enumerate effective SSH host keys"
        elif kind == "unsupported":
            stdout = f"hostkey {value}"
            error = "Unsupported effective HostKey path"
        elif kind in {"missing", "dangling"}:
            target = directory / "missing"
            if kind == "dangling":
                link = directory / "dangling"
                link.symlink_to(target)
                target = link
            stdout = f"hostkey {target}"
            error = "Private host key must be regular"
        elif kind == "extra":
            extra = ssh / "ssh_host_unconfigured_key"
            if value in {"symlink", "dangling"}:
                extra.symlink_to(key if value == "symlink" else directory / "missing")
            elif value == "directory":
                extra.mkdir()
            else:
                os.mkfifo(extra, 0o600)
            error = "Private host key must be regular"
        elif kind in {"extra-mode", "public"}:
            (ssh / "ssh_host_ed25519_key.pub").write_text("public fixture\n")
            if kind == "extra-mode":
                self.make_key(ssh / "ssh_host_extra_key").chmod(0o644)
                error = "root:root mode 0600"
        elif kind == "mode":
            key.chmod(value)
            error = "root:root mode 0600"
        elif kind == "ownership":
            ownership = value
            error = "root:root mode 0600"
        elif kind == "parent":
            real = directory / "real"
            nested = self.make_key(real / "nested" / "key")
            link = directory / "linked"
            link.symlink_to(real, target_is_directory=True)
            paths = [
                link / "nested" / "key",
                link / "nested" / ".." / "nested" / "key",
                link / ".." / "real" / "nested" / "key",
            ]
            immediate = directory / "immediate"
            immediate.symlink_to(nested.parent, target_is_directory=True)
            paths.append(immediate / "key")
            stdout = f"hostkey {paths[value]}"
            error = "Symlinked host-key parent"
        elif kind == "discovered-parent":
            link = directory / "linked-ssh"
            link.symlink_to(ssh, target_is_directory=True)
            discovery = str(link)
            stdout = f"hostkey {custom}"
            error = "Symlinked host-key parent"
        elif kind == "discovery":
            stdout = f"hostkey {custom}"
            missing = directory / "missing-discovery"
            not_directory = self.make_key(directory / "not-directory")
            discovery = {
                "missing": str(missing),
                "file": str(not_directory),
                "partial-missing": [str(ssh), str(missing)],
                "partial-file": [str(ssh), str(not_directory)],
                "unreadable": str(ssh),
            }[value]
            if value == "unreadable":
                # Permission bits are not a portable denial when contributors run as root.
                skipped = {str(ssh): "Permission denied"}
            error = "Incomplete private host-key discovery"
        else:
            self.fail(f"Unknown fixture kind: {kind}")
        options = {
            "stdout": stdout,
            "ownership": ownership,
            "returncode": returncode,
            "repeat": repeat,
            "expected_paths": expected_paths,
            "discovery": discovery,
            "skipped": skipped,
        }
        return self.write_tasks(directory, options), error

    def write_tasks(self, directory, options):
        tasks = yaml.safe_load((VERIFY / "hostkeys.yml").read_text())
        self.assertEqual(tasks[0]["ansible.builtin.command"], {"argv": ["/usr/sbin/sshd", "-T"]})
        command = directory / "sshd.py"
        command.write_text(
            "import sys\nassert sys.argv[1:] == ['-T']\n"
            f"print({options['stdout']!r})\nsys.exit({options['returncode']})\n"
        )
        tasks[0]["ansible.builtin.command"]["argv"] = [os.sys.executable, str(command), "-T"]
        finder = next(task for task in tasks if "ansible.builtin.find" in task)
        finder["ansible.builtin.find"]["paths"] = options["discovery"]
        if options["skipped"] is not None:
            tasks.insert(
                tasks.index(finder) + 1,
                {
                    "ansible.builtin.set_fact": {
                        "compat_hostkeys_found": "{{ compat_hostkeys_found | combine({'skipped_paths': "
                        + json.dumps(options["skipped"])
                        + "}) }}"
                    }
                },
            )
        # Preserve all real lstat fields; only substitute contributor uid/gid.
        tasks.insert(
            -1,
            {
                "ansible.builtin.set_fact": {
                    "compat_hostkeys_metadata": {
                        "results": "{{ compat_hostkeys_metadata.results | map('combine', "
                        + json.dumps({"stat": options["ownership"]})
                        + ", recursive=true) | list }}"
                    }
                }
            },
        )
        shutil.copyfile(VERIFY / "hostkey-parents.yml", directory / "hostkey-parents.yml")
        if options["repeat"] is not None:
            repeated = copy.deepcopy(tasks)
            repeat_command = directory / "sshd-repeat.py"
            repeat_command.write_text("import sys\nassert sys.argv[1:] == ['-T']\n" + f"print({options['repeat']!r})\n")
            repeated[0]["ansible.builtin.command"]["argv"] = [os.sys.executable, str(repeat_command), "-T"]
            tasks.extend(repeated)
            tasks.append(assertion("compat_hostkeys_paths == " + json.dumps(options["expected_paths"])))
        taskfile = directory / "hostkeys.yml"
        taskfile.write_text(yaml.safe_dump(tasks))
        return taskfile

    @staticmethod
    def snapshot(directory):
        # Never open fixture contents (including FIFOs) or follow fixture symlinks.
        return {
            str(path.relative_to(directory)): (
                (metadata := path.lstat()).st_mode,
                metadata.st_uid,
                metadata.st_gid,
                metadata.st_size,
                metadata.st_mtime_ns,
                metadata.st_ctime_ns,
                str(path.readlink()) if path.is_symlink() else None,
            )
            for path in directory.rglob("*")
        }

    def run_batch(self, directory, cases, offset):
        tasks = [{"ansible.builtin.set_fact": {"hostkey_outcomes": []}}]
        expected = []
        snapshots = []
        for index, (kind, value) in enumerate(cases, start=offset):
            root = directory / str(index)
            taskfile, error = self.prepare_case(root, kind, value)
            snapshots.append((root, self.snapshot(root)))
            expected.append({"case": index, "error": error or ""})
            tasks.extend(
                [
                    {"ansible.builtin.set_fact": {"hostkey_error": "", "compat_hostkeys_paths": []}},
                    {
                        "name": f"Run host-key fixture {index}: {kind} {value}",
                        "block": [{"ansible.builtin.include_tasks": str(taskfile)}],
                        # Record unexpected failures too; validate only after every include ran.
                        "rescue": [
                            {
                                "ansible.builtin.set_fact": {
                                    "hostkey_error": (
                                        "{{ ansible_failed_task.name ~ ': ' ~ (ansible_failed_result | to_json) }}"
                                    )
                                }
                            }
                        ],
                    },
                    {
                        "ansible.builtin.set_fact": {
                            "hostkey_outcomes": "{{ hostkey_outcomes + [{'case': "
                            + str(index)
                            + ", 'error': hostkey_error, 'paths': compat_hostkeys_paths}] }}"
                        }
                    },
                ]
            )
        tasks.append(assertion("hostkey_outcomes | length == " + str(len(expected))))
        for index, outcome in enumerate(expected):
            if cases[index][0] == "discovery":
                tasks.append(assertion(f"hostkey_outcomes[{index}].paths == []"))
            tasks.append(
                assertion(
                    f"hostkey_outcomes[{index}].case == {outcome['case']}",
                    (
                        json.dumps(outcome["error"]) + f" in hostkey_outcomes[{index}].error"
                        if outcome["error"]
                        else f"hostkey_outcomes[{index}].error == ''"
                    ),
                )
            )
        playbook = directory / f"play-{offset}.yml"
        playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]))
        completed = test_compat_molecule.CompatibilityTests.run_ansible(self, directory, playbook)
        for root, before in snapshots:
            self.assertEqual(self.snapshot(root), before, str(root))
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertIn("changed=0", completed.stdout)
        self.assertIn("failed=0", completed.stdout)
        return len(cases)

    def test_isolated_hostkey_fixtures_in_bounded_plays(self):
        cases = [("valid", None), ("repeat", None)]
        cases.extend(("empty", value) for value in ("", "port 22\nhostkeyagent none"))
        cases.append(("sshd", None))
        cases.extend(
            ("unsupported", value) for value in ("relative/key", "/keys/%h", "/keys/$USER", "/keys/*", "/keys/?")
        )
        cases.extend((kind, None) for kind in ("missing", "dangling"))
        cases.extend(("extra", value) for value in ("symlink", "dangling", "directory", "fifo"))
        cases.extend((kind, None) for kind in ("extra-mode", "public"))
        cases.extend(("mode", mode) for mode in (0o400, 0o644, 0o1600))
        cases.extend(("ownership", value) for value in ({"uid": 1, "gid": 0}, {"uid": 0, "gid": 1}))
        cases.extend(("parent", index) for index in range(4))
        cases.append(("discovered-parent", None))
        cases.extend(
            ("discovery", value) for value in ("missing", "file", "partial-missing", "partial-file", "unreadable")
        )
        started = time.monotonic()
        checked = 0
        plays = 0
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            for offset in range(0, len(cases), BATCH_SIZE):
                with self.subTest(offset=offset):
                    checked += self.run_batch(directory, cases[offset : offset + BATCH_SIZE], offset)
                    plays += 1
        self.assertEqual(checked, len(cases))
        print(f"Host-key fixtures: {checked}; plays: {plays}; elapsed: {time.monotonic() - started:.2f}s")

    def test_path_accumulation_is_one_nonlooping_task(self):
        tasks = yaml.safe_load((VERIFY / "hostkeys.yml").read_text())
        self.assertEqual(len(tasks), 10)
        setters = [task for task in tasks if "ansible.builtin.set_fact" in task]
        self.assertEqual(len(setters), 2)
        for task in setters:
            self.assertNotIn("loop", task)
            self.assertFalse(any(key.startswith("with_") for key in task))
        paths = [task for task in setters if "compat_hostkeys_paths" in task["ansible.builtin.set_fact"]]
        self.assertEqual(len(paths), 1)
        expression = paths[0]["ansible.builtin.set_fact"]["compat_hostkeys_paths"]
        for forbidden in ("compat_hostkeys_paths", "realpath", "normpath", "{%"):
            self.assertNotIn(forbidden, expression)
        gate = next(task for task in tasks if task["name"] == "Require complete private host-key discovery")
        self.assertEqual(gate["ansible.builtin.assert"]["that"], "compat_hostkeys_found.skipped_paths | length == 0")
        self.assertLess(tasks.index(gate), tasks.index(paths[0]))
        include = next(task for task in tasks if "ansible.builtin.include_tasks" in task)
        self.assertEqual(include["ansible.builtin.include_tasks"], "hostkey-parents.yml")

    def test_lexical_normalization_preserves_root_dotdot_and_case(self):
        tasks = yaml.safe_load((VERIFY / "hostkeys.yml").read_text())
        normalize = next(task for task in tasks if "compat_hostkeys_paths" in task.get("ansible.builtin.set_fact", {}))
        configured = ["/", "//", "/././", "/a//./b/./", "/a/../b/", "/a/.../.hidden/.", "/A", "/a", "/A"]
        discovered = ["/a", "/discovered//./key/"]
        expected = ["/", "/", "/", "/a/b", "/a/../b", "/a/.../.hidden", "/A", "/a", "/discovered/key"]
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary).resolve()
            playbook = directory / "normalize.yml"
            playbook.write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "localhost",
                            "gather_facts": False,
                            "vars": {
                                "compat_hostkeys_configured": configured,
                                "compat_hostkeys_found": {"files": [{"path": path} for path in discovered]},
                            },
                            "tasks": [normalize, assertion("compat_hostkeys_paths == " + json.dumps(expected))],
                        }
                    ]
                )
            )
            completed = test_compat_molecule.CompatibilityTests.run_ansible(self, directory, playbook)
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            self.assertIn("changed=0", completed.stdout)

    def test_tasks_never_read_hash_or_repair_keys(self):
        for name in ("hostkeys.yml", "hostkey-parents.yml"):
            tasks = yaml.safe_load((VERIFY / name).read_text())
            for task in tasks:
                module = next(key for key in task if key.startswith("ansible.builtin."))
                self.assertIn(
                    module,
                    {
                        "ansible.builtin.command",
                        "ansible.builtin.find",
                        "ansible.builtin.stat",
                        "ansible.builtin.assert",
                        "ansible.builtin.set_fact",
                        "ansible.builtin.include_tasks",
                    },
                )
                if module == "ansible.builtin.stat":
                    for option in ("follow", "get_checksum", "get_mime", "get_attributes"):
                        self.assertIs(task[module][option], False)
                elif module == "ansible.builtin.find":
                    self.assertEqual(task[module]["file_type"], "any")
                    for option in ("get_checksum", "follow", "recurse"):
                        self.assertIs(task[module][option], False)
                elif module == "ansible.builtin.command":
                    self.assertEqual(task[module], {"argv": ["/usr/sbin/sshd", "-T"]})
                    self.assertIs(task["changed_when"], False)


if __name__ == "__main__":
    unittest.main()
