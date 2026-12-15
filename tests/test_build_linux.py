"""Exercise the shell assembly helper with temporary paths and command shims."""

import os
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def invoke(*, fail="", selinux=False, uid="0", label="var_lib_t"):
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        commands = directory / "commands"
        shim = directory / "shim"
        shim.write_text("""#!/bin/bash
name=${0##*/}
printf '%s' "$name" >> "$COMMAND_LOG"
printf ' <%s>' "$@" >> "$COMMAND_LOG"
printf '\\n' >> "$COMMAND_LOG"
[[ $name != setenforce ]] || exit 97
[[ $name != "$FAIL_COMMAND" ]] || exit 1
case "$name" in
  id) echo "$TEST_UID" ;;
  selinuxenabled) [[ $TEST_SELINUX == 1 ]] ;;
  matchpathcon) echo "system_u:object_r:$TEST_LABEL:s0" ;;

  unshare) printf 'KIWI build output\\n' ;;
esac
""")
        shim.chmod(0o755)
        for name in (
            "id",
            "selinuxenabled",
            "setenforce",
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
                "TEST_LABEL": label,
                "TEST_SELINUX": str(int(selinux)),
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        stages = list((directory / "var/lib/kiwi-build").glob("build.*"))
        return (
            result,
            commands.read_text().replace(str(directory), "<sandbox>"),
            [path.stat().st_mode & 0o777 for path in stages],
        )


def test_direct_kiwi_call_uses_private_mounts_and_private_staging():
    result, commands, modes = invoke()
    assert result.returncode == 0, result.stderr
    assert modes == [0o700]
    assert "unshare <--mount> <--propagation> <private> </venv/bin/python> <-B> </venv/bin/kiwi-ng>" in commands
    assert "<--kiwi-file> <fedora-45.kiwi>" in commands
    assert "/var/cache/kiwi/fedora-45/aarch64>" in commands
    assert "KIWI build output" not in result.stdout
    assert "KIWI build output" in result.stderr


@pytest.mark.parametrize("label", ["var_lib_t", "rpm_var_lib_t"], ids=["needs-rule", "correct-label"])
def test_selinux_rule_is_persistent_and_narrow(label):
    result, commands, _ = invoke(selinux=True, label=label)
    assert result.returncode == 0, result.stderr
    lines = commands.splitlines()
    assert [line for line in lines if line.startswith("matchpathcon ")] == [
        "matchpathcon <-n> <<sandbox>/var/lib/kiwi-build>"
    ]
    assert [line for line in lines if line.startswith("semanage ")] == (
        ["semanage <fcontext> <-a> <-t> <rpm_var_lib_t> <<sandbox>/var/lib/kiwi-build(/.*)?>"]
        if label != "rpm_var_lib_t"
        else []
    )
    assert [line for line in lines if line.startswith("restorecon ")] == ["restorecon <<sandbox>/var/lib/kiwi-build>"]
    assert lines.index("restorecon <<sandbox>/var/lib/kiwi-build>") < next(
        index for index, line in enumerate(lines) if line.startswith("unshare ")
    )
    assert "setenforce" not in commands


def test_failed_build_retains_private_staging():
    result, _, modes = invoke(fail="unshare")
    assert result.returncode != 0
    assert modes == [0o700]
    assert "Build staging retained" in result.stderr
    assert result.stdout == ""


def test_cache_lock_failure_stops_build():
    result, commands, _ = invoke(fail="flock")
    assert result.returncode != 0
    assert "unshare" not in commands


def test_non_root_execution_is_rejected():
    result, commands, modes = invoke(uid="1000")
    assert result.returncode != 0
    assert "unshare" not in commands
    assert modes == []


def test_lima_provisions_dependencies_and_guest_local_build_environment():
    template = yaml.safe_load((ROOT / "lima/kiwi-builder.yaml").read_text())
    provisioning = template["provision"][0]["script"]
    assert "dnf install -y kiwi-systemdeps uv libguestfs-tools-c policycoreutils-python-utils" in provisioning
    assert "install -d -o lima -g lima -m 0755 /opt/kiwi-build /opt/kiwi-build/output" in provisioning
    assert template["env"]["UV_PROJECT_ENVIRONMENT"] == "/opt/kiwi-build/.venv"


@pytest.mark.parametrize(
    ("mount", "expected"),
    [
        ("/\n/proc", 0),
        ("/var/lib/os-prober/mount", 1),
        ("/var/lib/os-prober/mount/child", 1),
        (None, 1),
    ],
    ids=["ordinary-mounts", "probe-mount", "probe-descendant", "findmnt-failure"],
)
def test_probe_mount_guard_precedes_image_mutations(mount, expected):
    script = (ROOT / "kiwi/config.sh").read_text()
    assert script.index("mounts=$(findmnt") < script.index("passwd -l")
    # Execute the real script prefix, stopping before its first filesystem mutation.
    guard = script[: script.index("printf '\\nGRUB_DISABLE_OS_PROBER")]
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        shim = directory / "findmnt"
        shim.write_text("#!/bin/bash\n" + ("exit 1\n" if mount is None else "printf '%s\\n' \"$TEST_MOUNTS\"\n"))
        shim.chmod(0o755)
        result = subprocess.run(  # noqa: S603 - execute only the extracted non-mutating guard
            ["/bin/bash", "-c", guard],
            env={**os.environ, "PATH": f"{directory}:{os.environ['PATH']}", "TEST_MOUNTS": mount or ""},
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode == expected, result.stderr
