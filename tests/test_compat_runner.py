"""Exercise compatibility orchestration without network access or real guests."""

import hashlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml
from molecule.config import Config

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("compat_runner", ROOT / "scripts/test-compat.py")
compat = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compat)
RUN_COMMAND = compat.command


class CompatibilityRunnerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.image = self.root / "selected.qcow2"
        self.image.write_bytes(b"source image")
        self.work = self.root / "private"
        self.work.mkdir(mode=0o700)
        self.reports = self.root / "reports"
        self.commands = []
        self.environments = []
        self.base = True
        self.guest = True
        self.releases = {"base.json": "45", "guest.json": "45"}
        self.test_error = None
        self.destroy_error = None
        self.install_error = None
        self.pointer_remains = False
        self.modify = False
        self.listed_versions = dict(compat.VERSIONS)
        self.manifest_version = "1.0.0"
        for target, value in (
            (
                patch.dict(
                    os.environ,
                    {"COMPAT_REPORT_DIR": str(self.reports), "SECRET_TOKEN": "credential-canary"},
                    clear=True,
                ),
                None,
            ),
            (patch.object(compat.vm, "architecture", return_value="aarch64"), None),
            (patch.object(compat.vm, "image_path", return_value=self.image), "select"),
            (patch.object(compat, "command", side_effect=self.command), None),
            (patch("sys.stdout", new_callable=io.StringIO), "stdout"),
        ):
            mocked = target.start()
            self.addCleanup(target.stop)
            if value:
                setattr(self, value, mocked)
        original = compat.tempfile.mkdtemp

        def directory(*args, **kwargs):
            if kwargs.get("prefix") == ".molecule-compat-":
                self.assertEqual(kwargs["dir"], Path.home().resolve())
                return str(self.work)
            return original(*args, **kwargs)

        target = patch.object(compat.tempfile, "mkdtemp", side_effect=directory)
        target.start()
        self.addCleanup(target.stop)

    def command(self, argv, env, timeout):
        self.commands.append((argv, timeout))
        self.environments.append(env)
        if "install" in argv:
            if self.install_error:
                raise self.install_error
            for name, version in compat.VERSIONS.items():
                namespace, collection = name.split(".")
                path = self.work / "collections/ansible_collections" / namespace / collection
                path.mkdir(parents=True)
                (path / "MANIFEST.json").write_text(
                    json.dumps(
                        {
                            "collection_info": {
                                "namespace": namespace,
                                "name": collection,
                                "version": self.manifest_version if name == "drts.casc" else version,
                            }
                        }
                    )
                )
        if "list" in argv:
            return json.dumps(
                {
                    str(self.work / "collections/ansible_collections"): {
                        name: {"version": version} for name, version in self.listed_versions.items()
                    },
                    "/ambient/ansible_collections": {"untrusted.collection": {"version": "99"}},
                }
            )
        if "test" in argv:
            (self.work / "molecule").mkdir()
            (self.work / "molecule/vm-state").write_text("/private/state/ssh-key-and-overlay")
            if self.base:
                self.write_marker("base.json", "base_validation")
            if self.guest:
                self.write_marker("guest.json", "verification")
            if self.modify:
                self.image.write_bytes(b"modified source")
            if self.test_error:
                raise self.test_error
        if "destroy" in argv:
            if not self.pointer_remains:
                (self.work / "molecule/vm-state").unlink(missing_ok=True)
            if self.destroy_error:
                raise self.destroy_error
        return ""

    def write_marker(self, name, field):
        (self.work / name).write_text(
            json.dumps(
                {
                    field: "passed",
                    "fedora_release": self.releases[name],
                    "architecture": "aarch64",
                    "private_key": "credential-canary",
                }
            )
        )

    def run_report(self):
        code = compat.main()
        paths = list(self.reports.glob("aarch64-*/result.json"))
        self.assertEqual(len(paths), 1)
        self.assertNotIn(self.work, paths[0].parents)
        return code, json.loads(paths[0].read_text())

    def test_pins_are_exact_and_install_disables_dependency_resolution(self):
        requirements = yaml.safe_load((ROOT / "molecule/compat/requirements.yml").read_text())
        self.assertEqual(requirements, compat.REQUIREMENTS)
        self.assertEqual(requirements["collections"][0]["version"], "5592311a54ea7c7782db8a258f1e53b3edeae73c")
        code, report = self.run_report()
        self.assertEqual(code, 0)
        self.assertEqual(
            report["collections"], {"drts.casc": "1.0.0", "ansible.posix": "2.2.2", "ansible.utils": "6.1.1"}
        )
        self.assertIn("--no-deps", self.commands[0][0])
        self.assertEqual(self.commands[0][0][-2:], ["-p", str(self.work / "collections")])
        self.assertFalse(self.work.exists())

    def test_source_selection_delegates_to_helper_and_env_is_isolated(self):
        code, report = self.run_report()
        self.assertEqual(code, 0)
        self.select.assert_called_once_with("aarch64")
        self.assertEqual(report["image"]["path"], str(self.image))
        expected = hashlib.sha256(b"source image").hexdigest()
        self.assertEqual(report["image"]["sha256_before"], expected)
        self.assertEqual(report["image"]["sha256_after"], expected)
        for env in self.environments:
            self.assertEqual(env["IMAGE_PATH"], str(self.image))
            self.assertEqual(env["ANSIBLE_COLLECTIONS_SCAN_SYS_PATH"], "false")
            self.assertEqual(env["ANSIBLE_COLLECTIONS_PATH"], str(self.work / "collections"))
            self.assertEqual(env["COMPAT_COLLECTIONS_PATH"], env["ANSIBLE_COLLECTIONS_PATH"])
            self.assertEqual(env["MOLECULE_EPHEMERAL_DIRECTORY"], str(self.work / "molecule"))
            self.assertEqual(env["COMPAT_BASE_REPORT"], str(self.work / "base.json"))
            self.assertEqual(env["COMPAT_GUEST_REPORT"], str(self.work / "guest.json"))
            self.assertEqual(env["COMPAT_AIDE_BASELINE"], str(self.work / "aide.sha256"))
            self.assertTrue(Path(env["VM_LOG_DIR"]).is_relative_to(self.reports))
            self.assertEqual(Path(env["VM_LOG_DIR"]).name, "logs")
        self.assertGreaterEqual(compat.TEST_TIMEOUT, 1200)

    def test_inherited_json_callback_cannot_bypass_molecule_idempotence(self):
        with patch.dict(os.environ, {"ANSIBLE_STDOUT_CALLBACK": "ansible.posix.json"}):
            code, _ = self.run_report()
        self.assertEqual(code, 0)
        for env in self.environments:
            self.assertEqual(env["ANSIBLE_STDOUT_CALLBACK"], "ansible.builtin.default")
        # Exercise Molecule's actual environment merging, not only the wrapper's dictionary.
        with (
            patch.dict(os.environ, self.environments[-1], clear=True),
            patch("molecule.config.get_app"),
        ):
            config = Config(str(ROOT / "molecule/compat/molecule.yml"))
            self.assertEqual(config.provisioner.env["ANSIBLE_STDOUT_CALLBACK"], "ansible.builtin.default")

    def test_rejected_source_does_not_install_or_launch(self):
        self.select.side_effect = ValueError("ambiguous or non-standalone image")
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["test"], "not_run")
        self.assertEqual(self.commands, [])
        self.assertNotIn("image", report)

    def test_dependency_failure_does_not_launch_molecule_and_still_hashes(self):
        self.install_error = subprocess.CalledProcessError(1, ["install"], output="credential-canary")
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["test"], "not_run")
        self.assertEqual(report["source_unchanged"], "passed")
        self.assertFalse(any(argv[0] == "molecule" for argv, _ in self.commands))
        self.assertFalse(self.work.exists())

    def test_resolved_version_or_manifest_mismatch_fails_before_test(self):
        self.listed_versions["ansible.posix"] = "9.0.0"
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["test"], "not_run")
        self.assertEqual(report["collections"], {})

    def test_wrong_manifest_is_rejected(self):
        self.manifest_version = "0.9.0"
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["test"], "not_run")

    def test_test_failure_always_destroys_and_keeps_base_separate(self):
        self.test_error = subprocess.CalledProcessError(1, ["molecule", "test"])
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["base_validation"], "passed")
        self.assertEqual(report["compatibility"], "failed")
        self.assertEqual(report["cleanup"], "passed")
        self.assertEqual(self.commands[-1][0], ["molecule", "destroy", "-s", "compat"])

    def signal_exit_error(self, signum):
        process = MagicMock()
        process.communicate.return_value = ("", None)
        process.returncode = -signum
        with patch.object(compat.subprocess, "Popen") as popen:
            popen.return_value.__enter__.return_value = process
            with self.assertRaises(compat.TerminationUnconfirmed) as raised:
                RUN_COMMAND(["signal-exited-command"], {}, 1)
        return raised.exception

    def test_signal_exited_install_retains_work_and_skips_destroy(self):
        self.install_error = self.signal_exit_error(signal.SIGKILL)
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["cleanup"], "failed")
        self.assertEqual(report["test"], "not_run")
        self.assertEqual(report["error"], "TerminationUnconfirmed")
        self.assertTrue(self.work.exists())
        self.assertFalse(any("destroy" in argv for argv, _ in self.commands))

    def test_signal_exited_test_retains_work_and_pointer_without_destroy(self):
        self.test_error = self.signal_exit_error(signal.SIGTERM)
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["cleanup"], "failed")
        self.assertEqual(report["error"], "TerminationUnconfirmed")
        self.assertTrue((self.work / "molecule/vm-state").exists())
        self.assertFalse(any("destroy" in argv for argv, _ in self.commands))

    def test_timeout_retains_work_without_attempting_destroy(self):
        self.test_error = compat.TerminationUnconfirmed()
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["cleanup"], "failed")
        self.assertFalse(any("destroy" in argv for argv, _ in self.commands))
        self.assertTrue((self.work / "molecule/vm-state").exists())
        self.assertIn("workers may remain", self.stdout.getvalue())
        self.assertEqual(report["source_unchanged"], "passed")

    def test_interrupt_is_aborted_and_skips_destroy(self):
        self.test_error = KeyboardInterrupt()
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["result"], "aborted")
        self.assertEqual(report["cleanup"], "failed")
        self.assertEqual(report["source_unchanged"], "passed")
        self.assertFalse(any("destroy" in argv for argv, _ in self.commands))
        self.assertTrue((self.work / "molecule/vm-state").exists())

    def test_install_timeout_retains_work_even_without_a_vm_pointer(self):
        self.install_error = compat.TerminationUnconfirmed()
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["cleanup"], "failed")
        self.assertEqual(report["test"], "not_run")
        self.assertTrue(self.work.exists())
        self.assertFalse(any(argv[0] == "molecule" for argv, _ in self.commands))

    def test_detached_worker_survives_group_term_without_racing_destroy(self):
        worker = """
import json, os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
deadline = time.monotonic() + 5
while not (root / 'terminate').exists() and time.monotonic() < deadline:
    time.sleep(0.01)
(root / 'worker.json').write_text(json.dumps({
    'separate_session': os.getsid(0) != int(sys.argv[2]),
    'survived_term': (root / 'terminate').exists(),
}))
"""
        parent = """
import os, signal, subprocess, sys
from pathlib import Path
root = Path(sys.argv[1])
signal.signal(signal.SIGTERM, lambda *_: (root / 'terminate').touch())
worker = subprocess.Popen([sys.executable, '-c', sys.argv[2], str(root), str(os.getsid(0))],
                          start_new_session=True)
try:
    worker.wait(timeout=8)
finally:
    if worker.poll() is None:
        worker.kill()
    worker.wait()
    (root / 'reaped').touch()
"""

        def controlled_command(argv, env, timeout):
            if argv[:2] == ["molecule", "test"]:
                (self.work / "molecule").mkdir()
                (self.work / "molecule/vm-state").write_text("/private/retained-guest")
                return RUN_COMMAND([sys.executable, "-c", parent, str(self.work), worker], env, 1)
            return self.command(argv, env, timeout)

        with patch.object(compat, "command", side_effect=controlled_command):
            code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["cleanup"], "failed")
        self.assertEqual(report["error"], "TerminationUnconfirmed")
        self.assertTrue((self.work / "molecule/vm-state").exists())
        self.assertFalse(any("destroy" in argv for argv, _ in self.commands))
        self.assertEqual(
            json.loads((self.work / "worker.json").read_text()),
            {
                "separate_session": True,
                "survived_term": True,
            },
        )
        self.assertTrue((self.work / "reaped").exists())

    def test_missing_base_marker_never_reports_base_pass(self):
        self.base = False
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["base_validation"], "failed")
        self.assertEqual(report["compatibility"], "failed")

    def test_missing_guest_marker_never_reports_compatibility_pass(self):
        self.guest = False
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["base_validation"], "passed")
        self.assertEqual(report["compatibility"], "failed")

    def test_valid_but_mismatched_guest_release_cannot_pass_compatibility(self):
        self.releases["base.json"] = "44"
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["result"], "failed")
        self.assertEqual(report["base_validation"], "passed")
        self.assertEqual(report["fedora_release"], "44")
        self.assertEqual(report["compatibility"], "failed")
        for field in ("test", "cleanup", "source_unchanged"):
            self.assertEqual(report[field], "passed", field)
        self.assertFalse(self.work.exists())

    def test_cleanup_failure_retains_private_pointer(self):
        self.pointer_remains = True
        self.destroy_error = compat.TerminationUnconfirmed()
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["cleanup"], "failed")
        self.assertTrue((self.work / "molecule/vm-state").exists())

    def test_failed_destroy_retains_work_even_if_pointer_was_removed(self):
        self.test_error = subprocess.CalledProcessError(1, ["molecule", "test"])
        self.destroy_error = subprocess.CalledProcessError(1, ["molecule", "destroy"])
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["cleanup"], "failed")
        self.assertTrue(self.work.exists())
        self.assertFalse((self.work / "molecule/vm-state").exists())

    def test_successful_destroy_with_remaining_pointer_is_not_confirmation(self):
        self.pointer_remains = True
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["cleanup"], "failed")
        self.assertTrue((self.work / "molecule/vm-state").exists())

    def test_source_modification_fails_an_otherwise_successful_run(self):
        self.modify = True
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["result"], "failed")
        self.assertEqual(report["source_unchanged"], "failed")
        self.assertEqual(report["image"]["sha256_before"], hashlib.sha256(b"source image").hexdigest())
        self.assertEqual(report["image"]["sha256_after"], hashlib.sha256(b"modified source").hexdigest())
        for field in ("base_validation", "compatibility", "test", "cleanup"):
            self.assertEqual(report[field], "passed", field)
        self.assertFalse(self.work.exists())

    def test_source_modification_is_reported_even_after_test_failure(self):
        self.modify = True
        self.test_error = subprocess.CalledProcessError(1, ["molecule", "test"])
        code, report = self.run_report()
        self.assertEqual(code, 1)
        self.assertEqual(report["source_unchanged"], "failed")
        self.assertNotEqual(report["image"]["sha256_before"], report["image"]["sha256_after"])

    def test_report_does_not_copy_environment_markers_or_exception_contents(self):
        self.test_error = subprocess.CalledProcessError(1, ["credential-canary"], output="private-key")
        _, report = self.run_report()
        rendered = json.dumps(report)
        for secret in ("credential-canary", "SECRET_TOKEN", "private-key", "ssh-key-and-overlay", str(self.work)):
            self.assertNotIn(secret, rendered)

    def test_marker_rejects_wrong_architecture_or_non_numeric_release(self):
        for arch, release in (("x86_64", "45"), ("aarch64", "credential-canary")):
            with self.subTest(arch=arch, release=release):
                path = self.work / "marker.json"
                path.write_text(
                    json.dumps({"base_validation": "passed", "architecture": arch, "fedora_release": release})
                )
                with self.assertRaises(ValueError):
                    compat.marker(path, "base_validation", "aarch64")


class CommandTests(unittest.TestCase):
    def test_positive_exit_remains_an_ordinary_command_failure(self):
        process = MagicMock()
        process.communicate.return_value = ("", None)
        process.returncode = 1
        with patch.object(compat.subprocess, "Popen") as popen:
            popen.return_value.__enter__.return_value = process
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                compat.command(["molecule", "test", "-s", "compat"], {}, 1)
            self.assertEqual(raised.exception.returncode, 1)

    def test_timeout_attempts_graceful_exit_but_never_confirms_worker_shutdown(self):
        process = MagicMock()
        process.pid = 12345
        process.communicate.side_effect = subprocess.TimeoutExpired(["molecule"], 1)
        with (
            patch.object(compat.subprocess, "Popen") as popen,
            patch.object(compat.os, "killpg") as killpg,
        ):
            popen.return_value.__enter__.return_value = process
            with self.assertRaises(compat.TerminationUnconfirmed):
                compat.command(["molecule", "test", "-s", "compat"], {}, 1)
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            killpg.assert_called_once_with(12345, signal.SIGTERM)
            process.wait.assert_called_once_with(timeout=compat.TERMINATE_TIMEOUT)

    def test_graceful_timeout_escalates_only_parent_process_group(self):
        process = MagicMock()
        process.pid = 12345
        process.communicate.side_effect = KeyboardInterrupt()
        process.wait.side_effect = [subprocess.TimeoutExpired(["molecule"], compat.TERMINATE_TIMEOUT), 0]
        with (
            patch.object(compat.subprocess, "Popen") as popen,
            patch.object(compat.os, "killpg") as killpg,
        ):
            popen.return_value.__enter__.return_value = process
            with self.assertRaises(compat.TerminationUnconfirmed):
                compat.command(["molecule", "test", "-s", "compat"], {}, 1)
            self.assertEqual(
                [call.args for call in killpg.call_args_list],
                [
                    (12345, signal.SIGTERM),
                    (12345, signal.SIGKILL),
                ],
            )
            self.assertEqual(process.wait.call_count, 2)


if __name__ == "__main__":
    unittest.main()
