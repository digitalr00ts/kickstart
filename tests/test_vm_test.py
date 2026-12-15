"""Regression tests for the VM runner; no QEMU, Lima or SSH processes are started."""

import importlib.util
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest

SPEC = importlib.util.spec_from_file_location("vm_test", Path(__file__).resolve().parents[1] / "scripts/vm-test.py")
vm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vm)


@pytest.fixture
def _isolated_environment():
    with patch.dict(os.environ, {}, clear=True):
        yield


@pytest.fixture
def runtime(tmp_path, _isolated_environment):
    state = tmp_path / ".molecule-vm-test"
    state.mkdir(mode=0o700)
    with patch.object(Path, "home", return_value=tmp_path):
        yield SimpleNamespace(
            home=tmp_path, state=state, pointer=tmp_path / "vm-state", config=tmp_path / "instance-config.yml"
        )


def test_run_checks_status_bounds_runtime_and_stringifies_argv(runtime):
    argv = ["tool", runtime.home / "path with spaces", "literal;argument"]
    result = subprocess.CompletedProcess([str(arg) for arg in argv], 0, "output")
    with patch.object(vm.subprocess, "run", return_value=result) as run:
        assert vm.run(iter(argv), capture_output=True, text=True, env={"MODE": "test"}) is result
    run.assert_called_once_with(
        ["tool", str(runtime.home / "path with spaces"), "literal;argument"],
        check=True,
        timeout=300,
        capture_output=True,
        text=True,
        env={"MODE": "test"},
    )


@pytest.mark.parametrize(
    "error",
    [subprocess.CalledProcessError(17, ["tool"]), subprocess.TimeoutExpired(["tool"], 300)],
    ids=["CalledProcessError", "TimeoutExpired"],
)
@pytest.mark.usefixtures("_isolated_environment")
def test_run_propagates_subprocess_failures(error):
    with patch.object(vm.subprocess, "run", side_effect=error) as run, pytest.raises(type(error)) as failure:
        vm.run(["tool"])
    assert failure.value is error
    run.assert_called_once_with(["tool"], check=True, timeout=300)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("arm64", "aarch64"), ("aarch64", "aarch64"), ("amd64", "x86_64"), ("x86_64", "x86_64")],
    ids=["arm64-aarch64", "aarch64-aarch64", "amd64-x86_64", "x86_64-x86_64"],
)
@pytest.mark.usefixtures("_isolated_environment")
def test_native_architecture_aliases_and_rejection(raw, expected):
    with patch.object(vm.platform, "machine", return_value=raw):
        assert vm.architecture() == expected


def test_native_architecture_rejects_unsupported_cpu():
    with (
        patch.object(vm.platform, "machine", return_value="riscv64"),
        pytest.raises(ValueError, match="Unsupported native architecture: riscv64"),
    ):
        vm.architecture()


@pytest.mark.parametrize(
    "value",
    ["", "0", "22", "65536", "abc", "22.5", "\uff12\uff12\uff12\uff12", "-1"],
    ids=["empty", "0", "22", "65536", "abc", "22.5", "\uff12\uff12\uff12\uff12", "-1"],
)
@pytest.mark.usefixtures("_isolated_environment")
def test_default_port_and_validation(value):
    with (
        patch.dict(os.environ, {"VM_SSH_PORT": value}),
        pytest.raises(ValueError, match="VM_SSH_PORT must be an integer from 1024 to 65535"),
    ):
        vm.ssh_port()


@pytest.mark.usefixtures("_isolated_environment")
def test_maximum_port_is_accepted():
    with patch.dict(os.environ, {"VM_SSH_PORT": "65535"}):
        assert vm.ssh_port() == 65535


@pytest.mark.parametrize("count", [0, 1, 2], ids=["missing", "single", "ambiguous"])
def test_image_selection_requires_exactly_one_native_artifact(runtime, count):
    output = runtime.home / "output/aarch64"
    output.mkdir(parents=True)
    image = output / "fedora.qcow2"
    for path in [image, output / "other.qcow2"][:count]:
        path.touch()
    with patch.object(vm, "ROOT", runtime.home), patch.object(vm, "run") as run:
        run.return_value.stdout = b'{"format":"qcow2"}'
        if count == 1:
            assert vm.image_path("aarch64") == image
        else:
            with pytest.raises(ValueError, match="exactly one"):
                vm.image_path("aarch64")


@pytest.mark.usefixtures("_isolated_environment")
def test_explicit_image_must_be_absolute():
    with (
        patch.dict(os.environ, {"IMAGE_PATH": "relative.qcow2"}),
        pytest.raises(ValueError, match="IMAGE_PATH must be absolute"),
    ):
        vm.image_path("x86_64")


@pytest.mark.parametrize(
    ("info", "valid"),
    [
        pytest.param({"format": "qcow2"}, True, id="standalone-qcow2"),
        pytest.param({"format": "raw"}, False, id="raw"),
        pytest.param({"format": "qcow2", "backing-filename": "base"}, False, id="backing-file"),
        pytest.param({"format": "qcow2", "data-file": "external"}, False, id="data-file"),
        pytest.param(
            {"format": "qcow2", "format-specific": {"data": {"data-file": "external"}}},
            False,
            id="format-specific-data-file",
        ),
    ],
)
def test_explicit_image_must_be_absolute_standalone_qcow2(runtime, info, valid):
    image = runtime.home / "source.qcow2"
    image.touch()
    with patch.dict(os.environ, {"IMAGE_PATH": str(image)}), patch.object(vm, "run") as run:
        run.return_value.stdout = json.dumps(info)
        if valid:
            assert vm.image_path("aarch64") == image
        else:
            with pytest.raises(ValueError, match="Use a standalone QCOW2 source image"):
                vm.image_path("aarch64")


@pytest.mark.usefixtures("_isolated_environment")
def test_firmware_override_requires_both_files():
    with (
        patch.dict(os.environ, {"QEMU_EFI_CODE": "/missing"}),
        pytest.raises(ValueError, match="Set both QEMU_EFI_CODE and QEMU_EFI_VARS"),
    ):
        vm.firmware("x86_64", "/bin/qemu")


def test_firmware_override_requires_both_existing_files(runtime):
    code, variables = runtime.home / "code.fd", runtime.home / "vars.fd"
    code.touch()
    variables.touch()
    with patch.dict(os.environ, {"QEMU_EFI_CODE": str(code), "QEMU_EFI_VARS": str(variables)}):
        assert vm.firmware("aarch64", "/bin/qemu") == (code, variables)


@pytest.mark.parametrize(("system", "accel"), [("Linux", "kvm"), ("Darwin", "hvf")], ids=["Linux-kvm", "Darwin-hvf"])
@pytest.mark.parametrize(
    ("arch", "machine"), [("x86_64", "q35"), ("aarch64", "virt")], ids=["x86_64-q35", "aarch64-virt"]
)
def test_qemu_platform_matrix_uses_overlay_efi_and_loopback(runtime, arch, machine, system, accel):
    code, variables = runtime.home / "code.fd", runtime.home / "vars.fd"
    code.touch()
    variables.write_bytes(b"nvram")
    with (
        patch.object(vm.shutil, "which", return_value="/bin/qemu"),
        patch.object(vm, "firmware", return_value=(code, variables)),
        patch.object(vm.os, "access", return_value=True),
    ):
        args = vm.qemu_command(runtime.state, arch, system)
        assert f"{machine},accel={accel}" in args
        assert f"if=pflash,unit=0,format=raw,readonly=on,file={code}" in args
        assert f"if=pflash,unit=1,format=raw,readonly=off,file={runtime.state / 'efi-vars.fd'}" in args
        assert "user,id=net0,restrict=on,hostfwd=tcp:127.0.0.1:2222-:22" in args
        devices = [json.loads(args[i + 1]) for i, arg in enumerate(args) if arg == "-blockdev"]
        assert devices[0]["file"]["filename"] == str(runtime.state / "disk.qcow2")
        assert (runtime.state / "efi-vars.fd").read_bytes() == b"nvram"
        assert "-daemonize" not in args
        assert "-pidfile" not in args


@pytest.mark.parametrize("allow", [False, True], ids=["restricted", "outbound-enabled"])
def test_outbound_networking_requires_explicit_start_option(runtime, allow):
    code, variables = runtime.home / "code.fd", runtime.home / "vars.fd"
    code.touch()
    variables.touch()
    with (
        patch.object(vm.shutil, "which", return_value="/bin/qemu"),
        patch.object(vm, "firmware", return_value=(code, variables)),
        patch.object(vm.os, "access", return_value=True),
    ):
        args = vm.qemu_command(runtime.state, "aarch64", "Linux", allow_network=allow)
        network = args[args.index("-netdev") + 1]
        assert f"restrict={('off' if allow else 'on')}" in network
        assert "hostfwd=tcp:127.0.0.1:2222-:22" in network


@pytest.mark.parametrize("action", ["destroy", "_supervise"], ids=["destroy", "_supervise"])
@pytest.mark.usefixtures("_isolated_environment")
def test_network_flag_is_rejected_for_non_start_actions(action):
    with (
        patch.object(vm.sys, "argv", ["vm-test.py", action, "--allow-network"]),
        patch.object(vm.sys, "stderr", io.StringIO()),
        pytest.raises(SystemExit) as result,
    ):
        vm.main()
    assert result.value.code == 2


@pytest.mark.parametrize("accel", [None, "hvf", "tcg"], ids=["kvm-denied", "non-native-hvf", "explicit-tcg"])
def test_kvm_requires_access_and_tcg_is_explicit(runtime, accel):
    if accel is not None:
        os.environ["QEMU_ACCEL"] = accel
    with patch.object(vm.shutil, "which", return_value="/bin/qemu"), patch.object(vm.os, "access", return_value=False):
        if accel != "tcg":
            message = "KVM unavailable" if accel is None else "QEMU_ACCEL must be native acceleration or explicit tcg"
            with pytest.raises(ValueError, match=message):
                vm.qemu_command(runtime.state, "aarch64", "Linux")
        else:
            variables = runtime.home / "vars.fd"
            variables.touch()
            with patch.object(vm, "firmware", return_value=(variables, variables)):
                args = vm.qemu_command(runtime.state, "aarch64", "Linux")
            assert "virt,accel=tcg" in args
            assert "max" in args


def test_customization_only_writes_overlay_and_injects_ephemeral_auth_offline(runtime):
    image = runtime.home / "source.qcow2"
    image.write_bytes(b"source unchanged")
    with patch.object(vm, "run") as run:
        vm.customize(runtime.state, image, "Linux")
    commands = [call.args[0] for call in run.call_args_list]
    assert commands[0] == [
        "qemu-img",
        "create",
        "-f",
        "qcow2",
        "-F",
        "qcow2",
        "-b",
        image,
        runtime.state / "disk.qcow2",
    ]
    assert "ed25519" in commands[1]
    custom = commands[2]
    assert custom[custom.index("-a") + 1] == str(runtime.state / "disk.qcow2")
    assert "--no-network" in custom
    assert "--selinux-relabel" in custom
    assert "0:0:/etc/sudoers.d/99-molecule" in custom
    assert "/etc/ssh/" not in " ".join(custom)
    assert custom.index("--run-command") < custom.index("--ssh-inject")
    assert "admin:file:" in custom[custom.index("--ssh-inject") + 1]
    check = custom[custom.index("--run-command") + 1]
    assert "python3 -c" in check
    assert "passwd -l" not in check
    assert "rm -f" not in check
    assert shlex.split(check) == [
        "python3",
        "-c",
        (vm.ROOT / "molecule/default/verify-security.py").read_text(),
        "--offline",
        "&&",
        "install",
        "-d",
        "-m",
        "0755",
        "/etc/sudoers.d",
    ]
    assert custom.count("--upload") == 1
    assert (runtime.state / "sudoers").read_text() == "admin ALL=(ALL) NOPASSWD: ALL\n"
    assert not (runtime.state / "sshd.conf").exists()
    assert image.read_bytes() == b"source unchanged"


@pytest.mark.parametrize("status", [0, 17], ids=["0", "17"])
def test_offline_shell_delivers_checker_and_gates_install(runtime, status):
    # Mock image tools; execute only the generated shell against unprivileged shims.
    with patch.object(vm, "run") as run:
        vm.customize(runtime.state, runtime.home / "source.qcow2", "Linux")
    custom = run.call_args.args[0]
    command = custom[custom.index("--run-command") + 1]
    source = (vm.ROOT / "molecule/default/verify-security.py").read_text()
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        for name, exit_code in (("python3", status), ("install", 0)):
            shim = directory / name
            shim.write_text(
                f"#!{sys.executable}\n"
                "import json, sys\n"
                "from pathlib import Path\n"
                f"Path({str(directory / (name + '.json'))!r}).write_text(json.dumps(sys.argv[1:]))\n"
                f"sys.exit({exit_code})\n"
            )
            shim.chmod(0o700)
        result = subprocess.run(  # noqa: S603 -- Run generated shell with stub-only PATH, never libguestfs.
            ["/bin/sh", "-c", command],
            env={"PATH": str(directory)},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == status, result.stderr
        assert json.loads((directory / "python3.json").read_text()) == ["-c", source, "--offline"]
        install = directory / "install.json"
        if status:
            assert not install.exists()
        else:
            assert json.loads(install.read_text()) == ["-d", "-m", "0755", "/etc/sudoers.d"]


@pytest.mark.parametrize(
    ("index", "tool"),
    [(0, "qemu-img"), (1, "ssh-keygen"), (2, "virt-customize")],
    ids=["0-qemu-img", "1-ssh-keygen", "2-virt-customize"],
)
def test_customization_failure_stops_subsequent_commands_and_preserves_source(runtime, index, tool):
    image = runtime.home / "source.qcow2"
    image.write_bytes(b"source unchanged")
    error = subprocess.CalledProcessError(17, [tool])
    with (
        patch.object(vm.subprocess, "run", side_effect=[None] * index + [error]) as run,
        pytest.raises(subprocess.CalledProcessError) as failure,
    ):
        vm.customize(runtime.state, image, "Linux")
    assert failure.value is error
    assert [item.args[0][0] for item in run.call_args_list] == ["qemu-img", "ssh-keygen", "virt-customize"][: index + 1]
    for item in run.call_args_list:
        assert item.kwargs["check"]
        assert item.kwargs["timeout"] == 300
        assert all(isinstance(arg, str) for arg in item.args[0])
    assert image.read_bytes() == b"source unchanged"


def test_macos_customizes_in_existing_builder_and_requires_shared_image(runtime):
    with patch.object(vm, "run") as run:
        vm.customize(runtime.state, runtime.home / "source.qcow2", "Darwin")
        args = run.call_args.args[0]
        assert args[:7] == [
            "limactl",
            "shell",
            "kiwi-builder",
            "sudo",
            "env",
            "LIBGUESTFS_BACKEND=direct",
            "virt-customize",
        ]
        assert "start" not in args
        assert "create" not in args
        with pytest.raises(ValueError, match="under home"):
            vm.customize(runtime.state, Path("/not-shared/source.qcow2"), "Darwin")


def test_macos_customization_honors_selected_builder(runtime):
    with patch.dict(os.environ, {"LIMA_INSTANCE": "custom-builder"}), patch.object(vm, "run") as run:
        vm.customize(runtime.state, runtime.home / "source.qcow2", "Darwin")
        assert run.call_args.args[0][:3] == ["limactl", "shell", "custom-builder"]


def test_connection_config_is_admin_with_temporary_key(runtime):
    config = vm.connection_config(runtime.state, 2222)[0]
    assert config["instance"] == "instance"
    assert config["user"] == "admin"
    assert config["address"] == "127.0.0.1"
    assert config["port"] == 2222
    assert config["identity_file"] == str(runtime.state / "id_ed25519")
    assert "password" not in config


def test_destroy_waits_for_supervisor_before_deleting_and_is_idempotent(runtime):
    runtime.pointer.write_text(str(runtime.state))
    with patch.object(vm, "rpc") as rpc:

        def check_state(state, _action):
            assert state.exists()

        rpc.side_effect = check_state
        vm.destroy(runtime.pointer, runtime.config)
        rpc.assert_called_once_with(runtime.state, "stop")
    assert not runtime.state.exists()
    assert not runtime.pointer.exists()
    assert json.loads(runtime.config.read_text()) == []
    vm.destroy(runtime.pointer, runtime.config)


def test_destroy_archives_only_logs_after_shutdown(runtime):
    destination = runtime.home / "logs"
    os.environ["VM_LOG_DIR"] = str(destination)
    runtime.pointer.write_text(str(runtime.state))
    for name in ("console.log", "supervisor.log", "id_ed25519", "disk.qcow2"):
        (runtime.state / name).write_text(name)
    with patch.object(vm, "rpc") as rpc:
        rpc.side_effect = lambda *_: (runtime.state / "console.log").write_text("final console")
        vm.destroy(runtime.pointer, runtime.config)
    assert sorted(path.name for path in destination.iterdir()) == ["console.log", "supervisor.log"]
    assert (destination / "console.log").read_text() == "final console"
    assert not runtime.state.exists()


def test_unconfirmed_shutdown_still_archives_logs_and_retains_state(runtime):
    destination = runtime.home / "logs"
    os.environ["VM_LOG_DIR"] = str(destination)
    runtime.pointer.write_text(str(runtime.state))
    (runtime.state / "console.log").write_text("boot failure")
    (runtime.state / "supervisor.log").symlink_to(runtime.home / "secret")
    (runtime.home / "secret").write_text("not a log")
    with patch.object(vm, "rpc", side_effect=ConnectionRefusedError), pytest.raises(ConnectionRefusedError):
        vm.destroy(runtime.pointer, runtime.config)
    assert (destination / "console.log").read_text() == "boot failure"
    assert not (destination / "supervisor.log").exists()
    assert runtime.state.exists()
    assert runtime.pointer.exists()


def test_log_archive_failure_preserves_state_after_stopping(runtime):
    os.environ["VM_LOG_DIR"] = str(runtime.home / "logs")
    runtime.pointer.write_text(str(runtime.state))
    (runtime.state / "console.log").touch()
    with (
        patch.object(vm, "rpc") as rpc,
        patch.object(vm.shutil, "copyfile", side_effect=OSError("archive failed")),
        pytest.raises(OSError, match="archive failed"),
    ):
        vm.destroy(runtime.pointer, runtime.config)
    rpc.assert_called_once_with(runtime.state, "stop")
    assert runtime.state.exists()
    assert runtime.pointer.exists()


def test_unconfirmed_shutdown_keeps_overlay_keys_and_pointer(runtime):
    runtime.pointer.write_text(str(runtime.state))
    (runtime.state / "disk.qcow2").touch()
    with patch.object(vm, "rpc", side_effect=ConnectionRefusedError), pytest.raises(ConnectionRefusedError):
        vm.destroy(runtime.pointer, runtime.config)
    assert (runtime.state / "disk.qcow2").exists()
    assert runtime.pointer.exists()


@pytest.mark.parametrize("unsafe", ["home", "symlink", "public-mode"], ids=["home", "symlink", "public-mode"])
def test_unsafe_state_and_symlink_are_rejected(runtime, unsafe):
    state = runtime.home
    if unsafe == "symlink":
        state = runtime.home / ".molecule-vm-link"
        state.symlink_to(runtime.state, target_is_directory=True)
    elif unsafe == "public-mode":
        state = runtime.state
        state.chmod(0o755)
    runtime.pointer.write_text(str(state))
    with pytest.raises(ValueError, match="Refusing unsafe VM state directory"):
        vm.checked_state(runtime.pointer)


@pytest.mark.usefixtures("_isolated_environment")
def test_stop_uses_retained_child_and_waits_before_escalation():
    child = MagicMock()
    child.poll.return_value = None
    child.wait.side_effect = [subprocess.TimeoutExpired("qemu", 10), 0]
    vm.stop_child(child)
    assert child.mock_calls == [
        call.poll(),
        call.terminate(),
        call.wait(timeout=10),
        call.kill(),
        call.wait(timeout=10),
    ]


def test_stop_already_exited_child_only_polls():
    child = MagicMock()
    child.poll.return_value = 0
    vm.stop_child(child)
    assert child.mock_calls == [call.poll()]


@pytest.mark.usefixtures("_isolated_environment")
def test_stop_reaps_after_terminate_without_unnecessary_kill():
    child = MagicMock()
    child.poll.return_value = None
    vm.stop_child(child)
    assert child.mock_calls == [call.poll(), call.terminate(), call.wait(timeout=10)]


@pytest.mark.usefixtures("_isolated_environment")
def test_stop_propagates_failed_final_reap():
    child = MagicMock()
    child.poll.return_value = None
    error = subprocess.TimeoutExpired("qemu", 10)
    child.wait.side_effect = [subprocess.TimeoutExpired("qemu", 10), error]
    with pytest.raises(subprocess.TimeoutExpired) as failure:
        vm.stop_child(child)
    assert failure.value is error
    assert child.mock_calls == [
        call.poll(),
        call.terminate(),
        call.wait(timeout=10),
        call.kill(),
        call.wait(timeout=10),
    ]


def test_supervisor_acknowledges_only_after_child_exit(runtime):
    (runtime.state / "command.json").write_text('["qemu", "overlay-only"]')
    server, connection, child = MagicMock(), MagicMock(), MagicMock()
    server.accept.return_value = (connection, None)
    connection.__enter__.return_value = connection
    connection.recv.return_value = b"stop\n"
    child.poll.side_effect = [None, 0]
    child.wait.side_effect = [subprocess.TimeoutExpired("qemu", 10), 0]
    events = MagicMock()
    events.attach_mock(child, "child")
    events.attach_mock(connection.sendall, "acknowledge")
    with (
        patch.object(vm.signal, "signal"),
        patch.object(vm.socket, "socket") as sock,
        patch.object(vm.subprocess, "Popen", return_value=child) as popen,
    ):
        sock.return_value.__enter__.return_value = server
        vm.supervise(runtime.state)
    assert popen.call_args.args[0] == ["qemu", "overlay-only"]
    assert events.mock_calls == [
        call.child.poll(),
        call.child.terminate(),
        call.child.wait(timeout=10),
        call.child.kill(),
        call.child.wait(timeout=10),
        call.acknowledge(b'{"ok":true}\n'),
        call.child.poll(),
    ]


def test_supervisor_does_not_acknowledge_when_final_reap_fails(runtime):
    (runtime.state / "command.json").write_text('["qemu", "overlay-only"]')
    server, connection, child = MagicMock(), MagicMock(), MagicMock()
    server.accept.return_value = (connection, None)
    connection.__enter__.return_value = connection
    connection.recv.return_value = b"stop\n"
    child.poll.return_value = None
    child.wait.side_effect = subprocess.TimeoutExpired("qemu", 10)
    with (
        patch.object(vm.signal, "signal"),
        patch.object(vm.socket, "socket") as sock,
        patch.object(vm.subprocess, "Popen", return_value=child),
    ):
        sock.return_value.__enter__.return_value = server
        with pytest.raises(subprocess.TimeoutExpired):
            vm.supervise(runtime.state)
    connection.sendall.assert_not_called()
    assert (
        child.mock_calls
        == [call.poll(), call.terminate(), call.wait(timeout=10), call.kill(), call.wait(timeout=10)] * 2
    )


def test_ssh_retries_and_checks_admin_sudo(runtime):
    with patch.object(vm, "rpc"), patch.object(vm.time, "sleep"), patch.object(vm.subprocess, "run") as run:
        run.side_effect = [subprocess.TimeoutExpired("ssh", 8), MagicMock(returncode=1), MagicMock(returncode=0)]
        vm.wait_for_ssh(runtime.state, 2222)
        assert run.call_count == 3
        args = run.call_args.args[0]
        assert "admin@127.0.0.1" in args
        assert "sudo -n true" in args[-1]
        assert "IdentitiesOnly=yes" in args


def test_ssh_timeout_is_actionable(runtime):
    with (
        patch.object(vm.time, "monotonic", side_effect=[0, 241]),
        pytest.raises(RuntimeError, match=r"console.log"),
    ):
        vm.wait_for_ssh(runtime.state, 2222)


def test_start_reuses_live_scenario_not_second_guest(runtime):
    runtime.pointer.write_text(str(runtime.state))
    data = json.dumps(vm.connection_config(runtime.state, 3333))
    (runtime.state / "instance.json").write_text(data)
    (runtime.state / "command.json").write_text(json.dumps(["qemu", "-netdev", "user,id=net0,restrict=on"]))
    with (
        patch.object(vm, "rpc"),
        patch.object(vm, "wait_for_ssh") as wait,
        patch.object(vm.subprocess, "Popen") as popen,
    ):
        vm.start(runtime.pointer, runtime.config)
    popen.assert_not_called()
    wait.assert_called_once_with(runtime.state, 3333)
    assert runtime.config.read_text() == data


@pytest.mark.parametrize("current", [False, True], ids=["restricted-to-outbound", "outbound-to-restricted"])
def test_reuse_rejects_network_mode_changes_without_deleting_live_state(runtime, current):
    runtime.pointer.write_text(str(runtime.state))
    (runtime.state / "command.json").write_text(
        json.dumps(["qemu", "-netdev", f"user,id=net0,restrict={'off' if current else 'on'}"])
    )
    with pytest.raises(ValueError, match="network mode"), patch.object(vm, "rpc"):
        vm.start(runtime.pointer, runtime.config, allow_network=not current)
    assert runtime.pointer.exists()
    assert runtime.state.exists()


def test_start_failure_before_launch_removes_private_state(runtime):
    with (
        patch.object(vm.platform, "system", return_value="Linux"),
        patch.object(vm, "architecture", return_value="aarch64"),
        patch.object(vm, "image_path", return_value=runtime.home / "image.qcow2"),
        patch.object(vm.socket, "socket"),
        patch.object(vm, "qemu_command", side_effect=RuntimeError("firmware failed")),
        patch.object(vm, "customize") as customize,
        patch.object(vm.subprocess, "Popen") as popen,
        patch.object(vm, "rpc") as rpc,
        patch.object(vm, "wait_for_ssh") as wait,
        pytest.raises(RuntimeError, match="firmware failed"),
    ):
        vm.start(runtime.pointer, runtime.config)
    popen.assert_not_called()
    customize.assert_not_called()
    rpc.assert_not_called()
    wait.assert_not_called()
    assert list(runtime.home.glob(".molecule-vm-*")) == [runtime.state]
    assert not runtime.pointer.exists()
    assert not runtime.config.exists()


@pytest.mark.parametrize("system", ["Linux", "Darwin"], ids=["Linux", "Darwin"])
@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: subprocess.TimeoutExpired("virt-customize", 300),
        lambda: subprocess.CalledProcessError(1, "virt-customize"),
        KeyboardInterrupt,
        lambda: OSError("worker connection lost"),
    ],
    ids=["TimeoutExpired", "CalledProcessError", "KeyboardInterrupt", "OSError"],
)
def test_uncertain_customization_preserves_disk_and_blocks_start_and_destroy(
    runtime, prepared_start, error_factory, system
):
    popen, rpc, wait = prepared_start
    error = error_factory()

    def fail_customization(state, _image, _system):
        assert vm.checked_state(runtime.pointer) == state
        assert (state / "customization-pending").exists()
        (state / "disk.qcow2").write_bytes(b"worker may still be writing")
        raise error

    with (
        patch.object(vm.platform, "system", return_value=system),
        patch.object(vm, "customize", side_effect=fail_customization),
        pytest.raises(type(error)),
    ):
        vm.start(runtime.pointer, runtime.config)
    state = vm.checked_state(runtime.pointer)
    assert (state / "disk.qcow2").read_bytes() == b"worker may still be writing"
    for action in (vm.start, vm.destroy):
        with pytest.raises(RuntimeError, match="Customization shutdown unconfirmed"):
            action(runtime.pointer, runtime.config)
    popen.assert_not_called()
    rpc.assert_not_called()
    wait.assert_not_called()
    assert not runtime.config.exists()
    assert runtime.pointer.exists()


def test_failure_after_completed_customization_cleans_unlaunched_state(runtime, prepared_start):
    popen, rpc, _ = prepared_start
    unlink = Path.unlink
    failure = OSError("subsequent preparation failed")

    def remove_marker_then_fail(path, *args, **kwargs):
        unlink(path, *args, **kwargs)
        if path.name == "customization-pending":
            raise failure

    with (
        patch.object(Path, "unlink", autospec=True, side_effect=remove_marker_then_fail),
        pytest.raises(OSError, match="preparation failed"),
    ):
        vm.start(runtime.pointer, runtime.config)
    assert not runtime.pointer.exists()
    assert list(runtime.home.glob(".molecule-vm-*")) == [runtime.state]
    popen.assert_not_called()
    rpc.assert_not_called()


@pytest.fixture
def prepared_start(runtime):
    with ExitStack() as stack:
        yield prepare_start(runtime, stack)


def prepare_start(runtime, stack):
    for target, name, value in [
        (vm.platform, "system", "Linux"),
        (vm, "architecture", "aarch64"),
        (vm, "image_path", runtime.home / "source.qcow2"),
        (vm, "qemu_command", ["qemu", "private-overlay"]),
    ]:
        stack.enter_context(patch.object(target, name, return_value=value))
    stack.enter_context(patch.object(vm.socket, "socket"))
    stack.enter_context(patch.object(vm, "customize"))
    popen = stack.enter_context(patch.object(vm.subprocess, "Popen"))
    popen.return_value.poll.return_value = None
    rpc = stack.enter_context(patch.object(vm, "rpc", return_value={"ok": True}))
    wait = stack.enter_context(patch.object(vm, "wait_for_ssh"))
    stack.enter_context(patch.object(vm.sys, "stderr", io.StringIO()))
    return popen, rpc, wait


def test_start_publishes_config_only_after_readiness(runtime, prepared_start):
    popen, rpc, wait = prepared_start

    def check_unpublished(_state, _port):
        assert not runtime.config.exists()

    wait.side_effect = check_unpublished
    vm.start(runtime.pointer, runtime.config)
    state = vm.checked_state(runtime.pointer)
    assert state.stat().st_mode & 0o777 == 0o700
    assert not (state / "customization-pending").exists()
    assert json.loads(runtime.config.read_text()) == vm.connection_config(state, 2222)
    assert popen.call_args.kwargs["start_new_session"]
    assert popen.call_args.args[0][-2:] == ["_supervise", str(state)]
    rpc.assert_called_once_with(state, "status")
    vm.destroy(runtime.pointer, runtime.config)


def test_failed_readiness_stops_owned_guest_and_removes_secrets(runtime, prepared_start):
    _, rpc, wait = prepared_start
    wait.side_effect = RuntimeError("SSH failed")
    with pytest.raises(RuntimeError, match="SSH failed"):
        vm.start(runtime.pointer, runtime.config)
    assert rpc.call_args.args[1] == "stop"
    assert not runtime.pointer.exists()
    assert list(runtime.home.glob(".molecule-vm-*")) == [runtime.state]
    assert json.loads(runtime.config.read_text()) == []


def test_ambiguous_spawn_failure_preserves_potential_live_disk(runtime, prepared_start):
    popen, rpc, _ = prepared_start
    popen.side_effect = OSError("spawn interrupted")
    rpc.side_effect = ConnectionRefusedError
    with pytest.raises(OSError, match="spawn interrupted"):
        vm.start(runtime.pointer, runtime.config)
    assert vm.checked_state(runtime.pointer).exists()
    assert not runtime.config.exists()


@pytest.mark.parametrize(
    ("reply", "action", "error"),
    [
        pytest.param(b'{"ok":true}\n', "stop", None, id="acknowledged"),
        pytest.param(b'{"ok":false}\n', "status", "Guest is not running", id="negative-acknowledgement"),
        pytest.param(b"", "stop", "disconnected", id="disconnected"),
    ],
)
def test_rpc_requires_positive_acknowledgement(runtime, reply, action, error):
    with patch.object(vm.socket, "socket") as sock:
        client = sock.return_value.__enter__.return_value
        client.recv.return_value = reply
        if error is None:
            assert vm.rpc(runtime.state, "stop") == {"ok": True}
            client.sendall.assert_called_once_with(b"stop\n")
        else:
            with pytest.raises(RuntimeError, match=error):
                vm.rpc(runtime.state, action)
        client.sendall.assert_called_once_with(f"{action}\n".encode())


@pytest.mark.usefixtures("_isolated_environment")
def test_default_port():
    assert vm.ssh_port() == 2222
