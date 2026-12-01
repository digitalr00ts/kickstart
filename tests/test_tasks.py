"""Exercise contributor task dispatch with command shims, without builds or guests."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("mise"), "mise executable is not installed")
class MiseDispatchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="mise task tests ")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name).resolve()
        shutil.copyfile(ROOT / "mise.toml", self.directory / "mise.toml")
        with (self.directory / "mise.toml").open("rb") as config:
            tools = tomllib.load(config)["tools"]
        self.log = self.directory / "calls.jsonl"
        bin_directory = self.directory / "bin"
        bin_directory.mkdir()
        recorder = self.directory / "record.py"
        recorder.write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "call = [Path(sys.argv[1]).name, *sys.argv[2:]]\n"
            "with Path(os.environ['TASK_LOG']).open('a') as log:\n"
            "    log.write(json.dumps(call) + '\\n')\n"
            "sys.exit(23 if call == json.loads(os.environ.get('FAIL_CALL', 'null')) else 0)\n",
            encoding="utf-8",
        )
        for name in ("uv", "node", "prek", "bash", "limactl"):
            shim = bin_directory / name
            shim.write_text(
                f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(recorder))} "$0" "$@"\n',
                encoding="utf-8",
            )
            shim.chmod(0o755)
        # Ignore inherited mise settings and tools, even when launched via `mise run check:python`.
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("MISE_")}
        global_config = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "mise"
        self.env.update(
            {
                "HOME": str(self.directory / "home"),
                "XDG_CONFIG_HOME": str(self.directory / "config"),
                "PATH": os.pathsep.join((str(bin_directory), "/usr/bin", "/bin")),
                "MISE_CONFIG_DIR": str(self.directory / "config" / "mise"),
                "MISE_DATA_DIR": str(self.directory / "data"),
                "MISE_CACHE_DIR": str(self.directory / "cache"),
                "MISE_STATE_DIR": str(self.directory / "state"),
                "MISE_IGNORED_CONFIG_PATHS": os.pathsep.join(
                    (
                        str(global_config),
                        str(Path.home() / ".config" / "mise"),
                        os.environ.get("MISE_GLOBAL_CONFIG_FILE", str(global_config / "config.toml")),
                    )
                ),
                "MISE_TRUSTED_CONFIG_PATHS": str(self.directory),
                "MISE_AUTO_INSTALL": "false",
                "MISE_DISABLE_TOOLS": ",".join(tools),
                "MISE_OFFLINE": "true",
                "MISE_TASK_SHELL": "/bin/sh -c",
                "TASK_LOG": str(self.log),
            }
        )
        self.env.pop("FAIL_CALL", None)
        self.env.pop("LIMA_INSTANCE", None)

    def dispatch(self, task, *args, fail_call=None):
        self.log.unlink(missing_ok=True)
        env = self.env.copy()
        if fail_call is not None:
            env["FAIL_CALL"] = json.dumps(fail_call)
        result = subprocess.run(  # noqa: S603 -- Resolve installed mise; dispatch only controlled tasks and test shims.
            [shutil.which("mise"), "run", task, "--", *args],
            cwd=self.directory,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        calls = (
            [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
            if self.log.exists()
            else []
        )
        return result, calls

    def test_doctor_forwards_arguments_without_sync(self):
        # The shim checks forwarding, not doctor's validation of scope values.
        for scope in ("test", "scope with spaces"):
            with self.subTest(scope=scope):
                result, calls = self.dispatch("doctor", "--scope", scope)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(
                    calls, [["uv", "run", "--no-project", "python", "scripts/doctor.py", "--scope", scope]]
                )

    def test_build_forwards_version_and_architecture(self):
        result, calls = self.dispatch("build", "45", "aarch64")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, [["bash", "scripts/build.sh", "45", "aarch64"]])

    def test_project_uv_tasks_use_frozen_dependency_groups(self):
        for task, group in (
            ("setup:dev", "test"),
            ("test", "test"),
            ("test:compat", "test"),
            ("check:python", "test"),
            ("check:workflows", "test"),
            ("check:kiwi", "build"),
            ("lint:ansible", "lint"),
            ("docs:build", "docs"),
            ("docs:serve", "docs"),
        ):
            with self.subTest(task=task):
                result, calls = self.dispatch(task)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                uv_calls = [call for call in calls if call[0] == "uv"]
                self.assertTrue(uv_calls, calls)
                for call in uv_calls:
                    self.assertIn("--frozen", call)
                    self.assertIn("--group", call)
                    self.assertEqual(call[call.index("--group") + 1], group)

    def test_compatibility_is_explicit_and_separate_from_base_tests(self):
        result, calls = self.dispatch("test:compat")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, [["uv", "run", "--group", "test", "--frozen", "python", "scripts/test-compat.py"]])
        result, calls = self.dispatch("test")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, [["uv", "run", "--group", "test", "--frozen", "molecule", "test", "-s", "qemu"]])

    def test_check_kiwi_validates_both_releases_and_profiles(self):
        result, calls = self.dispatch("check:kiwi")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        coverage = []
        for call in calls:
            self.assertIn("kiwi-ng", call)
            self.assertIn("--kiwi-file", call)
            self.assertIn("--profile", call)
            coverage.append((call[call.index("--kiwi-file") + 1], call[call.index("--profile") + 1]))
        self.assertCountEqual(
            coverage,
            [(f"fedora-{version}.kiwi", profile) for version in ("44", "45") for profile in ("x86_64", "aarch64")],
        )

    def test_dev_setup_does_not_install_hooks_when_sync_fails(self):
        result, calls = self.dispatch("setup:dev")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sync = calls[0]
        self.assertEqual(sync[:2], ["uv", "sync"])
        self.assertIn(["prek", "install"], calls[1:])
        result, calls = self.dispatch("setup:dev", fail_call=sync)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, [sync])

    def test_ansible_lint_forwards_options(self):
        options = ["-v", "--force-color", "--fix"]
        result, calls = self.dispatch("lint:ansible", *options)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn("ansible-lint", calls[0])
        self.assertEqual(calls[0][-len(options) :], options)

    def test_docs_build_is_strict_and_preview_is_loopback_only(self):
        for task in ("docs:build", "docs:serve"):
            with self.subTest(task=task):
                result, calls = self.dispatch(task)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(calls), 1)
                call = calls[0]
                self.assertIn("zensical", call)
                if task == "docs:build":
                    self.assertIn("build", call)
                    self.assertIn("--strict", call)
                else:
                    self.assertIn("serve", call)
                    self.assertIn("--dev-addr", call)
                    self.assertEqual(call[call.index("--dev-addr") + 1], "127.0.0.1:8000")

    def test_lima_create_preserves_default_and_environment_instance(self):
        for instance in ("kiwi-builder", "builder with spaces"):
            with self.subTest(instance=instance):
                if instance != "kiwi-builder":
                    self.env["LIMA_INSTANCE"] = instance
                command = ["limactl", "start", "--tty=false", "--name", instance, "lima/kiwi-builder.yaml"]
                result, calls = self.dispatch("lima:create")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls, [command])

    def test_lima_preserves_defaults_arguments_and_environment_precedence(self):
        for args, instance_env, expected in (
            ([], None, ["stop", "kiwi-builder"]),
            (["start"], None, ["start", "kiwi-builder"]),
            (["stop"], "builder with spaces", ["stop", "builder with spaces"]),
            (["start", "explicit builder"], "ignored builder", ["start", "explicit builder"]),
        ):
            with self.subTest(args=args, instance_env=instance_env):
                if instance_env is None:
                    self.env.pop("LIMA_INSTANCE", None)
                else:
                    self.env["LIMA_INSTANCE"] = instance_env
                command = ["limactl", *expected]
                result, calls = self.dispatch("lima", *args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(calls, [command])


if __name__ == "__main__":
    unittest.main()
