"""Exercise the shell assembly helper with temporary paths and command shims."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class BuildLinuxTests(unittest.TestCase):
    def invoke(self, *, fail="", selinux=False, uid="0"):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            commands = directory / "commands"
            shim = directory / "shim"
            shim.write_text("""#!/bin/bash
name=${0##*/}
printf '%s' "$name" >> "$COMMAND_LOG"
printf ' <%s>' "$@" >> "$COMMAND_LOG"
printf '\\n' >> "$COMMAND_LOG"
[[ $name != "$FAIL_COMMAND" ]] || exit 1
case "$name" in
  id) echo "$TEST_UID" ;;
  selinuxenabled) [[ $TEST_SELINUX == 1 ]] ;;
  matchpathcon) echo system_u:object_r:var_lib_t:s0 ;;

  unshare) printf 'KIWI build output\\n' ;;
esac
""")
            shim.chmod(0o755)
            for name in (
                "id",
                "selinuxenabled",
                "matchpathcon",
                "semanage",
                "restorecon",
                "flock",
                "unshare",
            ):
                (directory / name).symlink_to(shim)
            script = (ROOT / "scripts/build-linux.sh").read_text()
            for path in ("/var/lib/kiwi-build", "/var/cache/kiwi"):
                script = script.replace(path, str(directory / path.lstrip("/")))
            helper = directory / "build-linux.sh"
            helper.write_text(script)
            result = subprocess.run(  # noqa: S603 - controlled shell helper and shims
                [
                    "/bin/bash",
                    str(helper),
                    str(ROOT),
                    "45",
                    "aarch64",
                    "/venv/bin/python",
                    "/venv/bin/kiwi-ng",
                ],
                env={
                    **os.environ,
                    "PATH": f"{directory}:{os.environ['PATH']}",
                    "COMMAND_LOG": str(commands),
                    "FAIL_COMMAND": fail,
                    "TEST_UID": uid,
                    "TEST_SELINUX": str(int(selinux)),
                },
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            stages = list((directory / "var/lib/kiwi-build").glob("build.*"))
            return result, commands.read_text(), [path.stat().st_mode & 0o777 for path in stages]

    def test_direct_kiwi_call_uses_private_mounts_and_private_staging(self):
        result, commands, modes = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(modes, [0o700])
        self.assertIn(
            "unshare <--mount> <--propagation> <private> </venv/bin/python> <-B> </venv/bin/kiwi-ng>", commands
        )
        self.assertIn("<--kiwi-file> <fedora-45.kiwi>", commands)
        self.assertIn("/var/cache/kiwi/fedora-45/aarch64>", commands)
        self.assertNotIn("KIWI build output", result.stdout)
        self.assertIn("KIWI build output", result.stderr)

    def test_selinux_rule_is_persistent_and_narrow(self):
        result, commands, _ = self.invoke(selinux=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("semanage <fcontext> <-a> <-t> <rpm_var_lib_t>", commands)
        self.assertIn("restorecon", commands)
        self.assertNotIn("setenforce", commands)

    def test_failed_build_retains_private_staging(self):
        result, _, modes = self.invoke(fail="unshare")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(modes, [0o700])
        self.assertIn("Build staging retained", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_cache_lock_failure_stops_build(self):
        result, commands, _ = self.invoke(fail="flock")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("unshare", commands)

    def test_non_root_execution_is_rejected(self):
        result, commands, modes = self.invoke(uid="1000")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("unshare", commands)
        self.assertEqual(modes, [])

    def test_lima_needs_no_additional_disk_or_dnf_cache_configuration(self):
        template = yaml.safe_load((ROOT / "lima/kiwi-builder.yaml").read_text())
        self.assertNotIn("additionalDisks", template)
        provisioning = template["provision"][0]["script"]
        self.assertNotIn("kiwi-cache", provisioning)
        self.assertNotIn("system_cachedir", provisioning)
        self.assertIn("dnf install", provisioning)

    def test_probe_mount_guard_precedes_image_mutations(self):
        script = (ROOT / "kiwi/config.sh").read_text()
        self.assertLess(script.index("mounts=$(findmnt"), script.index("passwd -l"))
        guard = script.split("# Refuse", 1)[1].split("printf '\\nGRUB_DISABLE_OS_PROBER", 1)[0]
        guard = "set -euo pipefail\n# Refuse" + guard
        for mount, expected in (
            ("/\n/proc", 0),
            ("/var/lib/os-prober/mount", 1),
            ("/var/lib/os-prober/mount/child", 1),
            (None, 1),
        ):
            with self.subTest(mount=mount), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                shim = directory / "findmnt"
                shim.write_text(
                    "#!/bin/bash\n" + ("exit 1\n" if mount is None else "printf '%s\\n' \"$TEST_MOUNTS\"\n")
                )
                shim.chmod(0o755)
                result = subprocess.run(  # noqa: S603 - execute only the extracted non-mutating guard
                    ["/bin/bash", "-c", guard],
                    env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}", "TEST_MOUNTS": mount or ""},
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
                self.assertEqual(result.returncode, expected, result.stderr)


if __name__ == "__main__":
    unittest.main()
