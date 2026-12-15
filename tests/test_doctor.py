"""Host doctor regressions; never execute host tools, create files or start guests."""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

SPEC = importlib.util.spec_from_file_location("doctor", Path(__file__).resolve().parents[1] / "scripts/doctor.py")
doctor = importlib.util.module_from_spec(SPEC)
previous = sys.dont_write_bytecode
try:
    sys.dont_write_bytecode = True
    SPEC.loader.exec_module(doctor)
finally:
    sys.dont_write_bytecode = previous
vm = doctor.load_helpers()
load_helpers = doctor.load_helpers
firmware = vm.firmware


@pytest.fixture
def host():
    host = SimpleNamespace()
    patches = {
        "env": patch.dict(os.environ, {}, clear=True),
        "system": patch.object(doctor.platform, "system", return_value="Linux"),
        "machine": patch.object(doctor.platform, "machine", return_value="x86_64"),
        "helpers": patch.object(doctor, "load_helpers", return_value=vm),
        "root": patch.object(doctor, "ROOT", Path("/doctor-home/checkout")),
        "home": patch.object(Path, "home", return_value=Path("/doctor-home")),
        "uid": patch.object(doctor.os, "geteuid", return_value=1000),
        "access": patch.object(doctor.os, "access", return_value=True),
        "which": patch.object(doctor.shutil, "which", side_effect=lambda name: f"/bin/{name}"),
        "firmware": patch.object(vm, "firmware", return_value=(Path("/efi/code"), Path("/efi/vars"))),
        "run": patch.object(
            doctor.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(
                [], 0, stdout="Accelerators supported in QEMU binary:\nhvf\ntcg\n", stderr=""
            ),
        ),
    }
    with ExitStack() as stack:
        for name, patcher in patches.items():
            setattr(host, name, stack.enter_context(patcher))
        # Fail immediately if a future doctor starts a process outside the allowlisted probe or writes state.
        for target, name in [
            (subprocess, "Popen"),
            (Path, "write_text"),
            (Path, "write_bytes"),
            (Path, "mkdir"),
            (Path, "touch"),
            (Path, "unlink"),
            (Path, "open"),
        ]:
            patcher = patch.object(target, name, side_effect=AssertionError(f"Forbidden: {name}"))
            stack.enter_context(patcher)

        yield host


def invoke(*args):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        status = doctor.main(list(args))
    return status, output.getvalue()


def checked_tools(host):
    return {call.args[0] for call in host.which.call_args_list}


def test_linux_default_checks_all_and_does_not_run_commands(host):
    status, output = invoke()
    assert status == 0, output
    assert "Summary:" in output
    assert "0 failed (all)" in output
    assert {
        "uv",
        "sudo",
        "dnf5",
        "rpm",
        "mount",
        "umount",
        "chroot",
        "losetup",
        "lsblk",
        "parted",
        "sgdisk",
        "mkfs.btrfs",
        "btrfs",
        "mkfs.vfat",
        "qemu-img",
        "qemu-system-x86_64",
        "ssh",
        "ssh-keygen",
        "virt-customize",
    } <= checked_tools(host)
    host.access.assert_called_once_with("/dev/kvm", os.R_OK | os.W_OK)
    host.firmware.assert_called_once_with("x86_64", "/bin/qemu-system-x86_64")
    host.run.assert_not_called()
    for text in (
        "no proof KIWI systemdeps",
        "Lima guest readiness",
        "actual acceleration/boot",
        "docs/building.md",
        "docs/testing.md",
        "No built image is required",
    ):
        assert text in output


def test_build_scope_root_needs_no_sudo_or_test_tools(host):
    host.uid.return_value = 0
    status, output = invoke("--scope", "build")
    assert status == 0, output
    assert "sudo" not in checked_tools(host)
    assert "virt-customize" not in checked_tools(host)
    assert "ssh" not in checked_tools(host)
    host.access.assert_not_called()
    host.firmware.assert_not_called()
    host.run.assert_not_called()


def test_test_scope_does_not_require_build_tools(host):
    assert invoke("--scope", "test")[0] == 0
    assert "dnf5" not in checked_tools(host)
    assert "sudo" not in checked_tools(host)


def test_missing_tools_all_reported_and_other_checks_continue(host):
    host.which.side_effect = lambda name: None if name in ("uv", "sudo", "ssh") else f"/bin/{name}"
    status, output = invoke()
    assert status == 1
    for tool in ("uv", "sudo", "ssh"):
        assert f"FAIL: {tool}:" in output
    assert "3 failed" in output
    assert "Install" in output
    host.firmware.assert_called_once()


@pytest.mark.parametrize(
    ("raw", "arch"), [("arm64", "aarch64"), ("x86_64", "x86_64")], ids=["arm64-aarch64", "x86_64-x86_64"]
)
def test_macos_native_matrix_and_only_read_only_accelerator_probe(host, raw, arch):
    host.system.return_value = "Darwin"
    host.machine.return_value = raw

    status, output = invoke()
    assert status == 0, output
    assert checked_tools(host) == {"uv", "limactl", "qemu-img", f"qemu-system-{arch}", "ssh", "ssh-keygen"}
    host.run.assert_called_once_with(
        [f"/bin/qemu-system-{arch}", "-accel", "help"],
        check=True,
        timeout=5,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert "not proof it is usable" in output
    host.access.assert_not_called()


def test_macos_build_only_and_checkout_outside_home(host):
    host.system.return_value = "Darwin"
    with patch.object(doctor, "ROOT", Path("/outside/checkout")):
        status, output = invoke("--scope", "build")
    assert status == 1
    assert "FAIL: Keep the checkout under home" in output
    assert checked_tools(host) == {"uv", "limactl"}
    host.run.assert_not_called()


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/doctor-home/nonexistent.qcow2", 0),
        ("relative.qcow2", 1),
        ("/outside/image.qcow2", 1),
        ("", 1),
        ("/doctor-home/../outside/image.qcow2", 1),
    ],
    ids=["missing-image-under-home", "relative", "outside-home", "empty", "parent-escape"],
)
def test_macos_image_path_absolute_under_home_without_existence_check(host, path, expected):
    host.system.return_value = "Darwin"
    with patch.dict(os.environ, {"IMAGE_PATH": path}):
        status, output = invoke("--scope", "test")
        assert status == expected, output
        assert "IMAGE_PATH must be absolute and under home" in output


@pytest.mark.parametrize(
    ("system", "invalid"),
    [("Linux", "hvf"), ("Darwin", "kvm"), ("Linux", ""), ("Darwin", "hvf:tcg")],
    ids=["Linux-hvf", "Darwin-kvm", "Linux-empty", "Darwin-hvf:tcg"],
)
def test_invalid_acceleration_and_explicit_tcg(host, system, invalid):
    with patch.dict(os.environ, {"QEMU_ACCEL": invalid}):
        host.system.return_value = system
        status, output = invoke("--scope", "test")
        assert status == 1
        assert "FAIL: QEMU_ACCEL" in output


@pytest.mark.parametrize("system", ["Linux", "Darwin"], ids=["linux", "macos"])
def test_explicit_tcg_does_not_probe_acceleration(host, system):
    host.system.return_value = system
    with patch.dict(os.environ, {"QEMU_ACCEL": "tcg"}):
        assert invoke("--scope", "test")[0] == 0
    host.access.assert_not_called()
    host.run.assert_not_called()


def test_linux_kvm_permissions(host):
    host.access.return_value = False
    status, output = invoke("--scope", "test")
    assert status == 1
    assert "enable /dev/kvm access or set QEMU_ACCEL=tcg" in output
    host.firmware.assert_called_once()


def test_firmware_failure_and_missing_native_qemu(host):
    host.firmware.side_effect = ValueError("Set both QEMU_EFI_CODE and QEMU_EFI_VARS")
    status, output = invoke("--scope", "test")
    assert status == 1
    assert "FAIL: EFI:" in output
    assert "QEMU_EFI_VARS" in output


def test_missing_native_qemu_skips_firmware_lookup(host):
    host.which.side_effect = lambda name: None if name.startswith("qemu-system-") else f"/bin/{name}"
    status, output = invoke("--scope", "test")
    assert status == 1
    assert "EFI lookup unavailable" in output
    host.firmware.assert_not_called()
    host.run.assert_not_called()


@pytest.mark.parametrize(
    "overrides",
    [
        {"QEMU_EFI_CODE": "/missing/code"},
        {"QEMU_EFI_CODE": "/missing/code", "QEMU_EFI_VARS": "/missing/vars"},
    ],
    ids=["partial-override", "missing-pair"],
)
def test_real_firmware_helper_rejects_partial_or_missing_overrides(host, overrides):
    host.firmware.side_effect = firmware
    with patch.dict(os.environ, overrides), patch.object(Path, "is_file", return_value=False):
        status, output = invoke("--scope", "test")
        assert status == 1
        assert "FAIL: EFI:" in output
        assert "QEMU_EFI_CODE" in output
    host.run.assert_not_called()


def test_linux_arm_alias_uses_native_qemu(host):
    host.machine.return_value = "arm64"
    status, output = invoke("--scope", "test")
    assert status == 0, output
    host.firmware.assert_called_once_with("aarch64", "/bin/qemu-system-aarch64")
    assert "qemu-system-x86_64" not in checked_tools(host)


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired("qemu", 5),
        subprocess.CalledProcessError(1, "qemu"),
        OSError("cannot execute"),
    ],
    ids=["TimeoutExpired", "CalledProcessError", "OSError"],
)
def test_macos_accelerator_query_timeout_failure_and_no_hvf(host, error):
    host.system.return_value = "Darwin"
    host.run.side_effect = error
    status, output = invoke("--scope", "test")
    assert status == 1
    assert "Cannot query QEMU accelerators" in output
    assert "Summary:" in output


def test_macos_accelerator_query_without_hvf(host):
    host.system.return_value = "Darwin"
    host.run.return_value.stdout = "tcg\nnot-hvf\n"
    status, output = invoke("--scope", "test")
    assert status == 1
    assert "install HVF-capable QEMU" in output


def test_unsupported_os_and_architecture_still_summarize(host):
    host.system.return_value = "Windows"
    status, output = invoke()
    assert status == 1
    assert "Host OS: Windows" in output
    host.helpers.assert_not_called()
    assert checked_tools(host) == {"uv"}


def test_unsupported_architecture_still_summarizes(host):
    host.system.return_value = "Linux"
    host.machine.return_value = "riscv64"
    status, output = invoke()
    assert status == 1
    assert "Unsupported native architecture" in output
    assert "Summary:" in output
    host.run.assert_not_called()


@pytest.mark.usefixtures("host")
@pytest.mark.parametrize("fails", [False, True], ids=["success", "import-error"])
def test_helper_import_disables_bytecode_and_restores_flag_even_on_failure(fails):
    spec = MagicMock()
    observed = []
    failure = ImportError("broken helper")

    def execute(_module):
        observed.append(sys.dont_write_bytecode)
        if fails:
            raise failure

    spec.loader.exec_module.side_effect = execute
    before = sys.dont_write_bytecode
    with (
        patch.object(doctor.importlib.util, "spec_from_file_location", return_value=spec),
        patch.object(doctor.importlib.util, "module_from_spec", return_value=MagicMock()),
    ):
        if fails:
            with pytest.raises(ImportError, match="broken helper"):
                load_helpers()
        else:
            load_helpers()
        assert observed == [True]
        assert sys.dont_write_bytecode == before
