"""Check declared image account and package policy without building an image."""

import base64
import contextlib
import hashlib
import importlib.util
import io
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("guest_security", ROOT / "molecule/default/verify-security.py")
security = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(security)


# Compare fingerprints with https://fedoraproject.org/security/ before replacing keys.
# Exported from https://fedoraproject.org/fedora.gpg; SHA-256 also pins certifications.
FEDORA_KEYS = {
    "44": (
        "36F612DCF27F7D1A48A835E4DBFCF71C6D9F90A6",
        "93642aec521a1e5e96dd715f7ae0ec0850ebc9de09a94ce03cae5263f26cc18a",
    ),
    "45": (
        "4F50A6114CD5C6976A7F1179655A4B02F577861E",
        "846912c73a910dab32da8ef0c0d68cb89d11ff514f598d2d1dd96d04d58b2425",
    ),
}


def assert_repository_security(image, release):
    preferences = [item for item in image["preferences"] if "@profiles" not in item]
    assert len(preferences) == 1
    assert preferences[0]["rpm-check-signatures"] == "true"
    repositories = image["repository"]
    assert [repo["@alias"] for repo in repositories] == [f"fedora-{release}", "fedora-updates"]
    assert [repo["@priority"] for repo in repositories] == ["1", "1"]
    for repo, expected in zip(repositories, (f"fedora-{release}", f"updates-released-f{release}"), strict=True):
        assert repo["@package_gpgcheck"] == "true"
        assert repo["@sourcetype"] == "metalink"
        source = repo["source"]
        url = urlsplit(source["@path"])
        assert (url.scheme, url.netloc, url.path) == ("https", "mirrors.fedoraproject.org", "/metalink")
        assert not (url.fragment)
        assert parse_qs(url.query) == {"repo": [expected], "arch": ["$basearch"], "protocol": ["https"]}
        assert source["signing"] == [{"@key": f"this://keys/RPM-GPG-KEY-fedora-{release}-primary"}]


@pytest.mark.parametrize("release", FEDORA_KEYS, ids=["fedora-44", "fedora-45"])
def test_repositories_enforce_signatures_with_release_specific_keys_and_https_metalinks(release):
    image = yaml.safe_load((ROOT / f"kiwi/fedora-{release}.kiwi").read_text())["image"]
    assert_repository_security(image, release)


@pytest.mark.parametrize(("release", "key_pin"), FEDORA_KEYS.items(), ids=["fedora-44", "fedora-45"])
def test_vendored_public_keys_match_authoritative_fingerprints_and_complete_key_pins(release, key_pin):
    fingerprint, digest = key_pin
    key = (ROOT / f"kiwi/keys/RPM-GPG-KEY-fedora-{release}-primary").read_bytes()
    assert hashlib.sha256(key).hexdigest() == digest
    lines = key.decode("ascii").splitlines()
    assert lines[0] == "-----BEGIN PGP PUBLIC KEY BLOCK-----"
    assert lines[-1] == "-----END PGP PUBLIC KEY BLOCK-----"
    packet = base64.b64decode("".join(line for line in lines[2:-1] if not line.startswith("=")), validate=True)
    # GnuPG exports these v4 public-key packets with a two-octet old-format length.
    assert packet[0] == 0x99
    length = int.from_bytes(packet[1:3], "big")
    assert packet[3] == 4
    assert hashlib.sha1(packet[: length + 3], usedforsecurity=False).hexdigest().upper() == fingerprint


@pytest.mark.parametrize("release", FEDORA_KEYS, ids=["fedora-44", "fedora-45"])
@pytest.mark.parametrize("profile", ["x86_64", "aarch64"], ids=["x86_64", "aarch64"])
def test_os_prober_hard_dependency_is_not_excluded_from_either_profile(release, profile):
    image = yaml.safe_load((ROOT / f"kiwi/fedora-{release}.kiwi").read_text())["image"]
    groups = [group for group in image["packages"] if group.get("@profiles", profile) == profile]
    assert "os-prober" not in {item["@name"] for group in groups for item in group.get("ignore", [])}
    assert "os-prober" not in {item["@name"] for group in groups for item in group.get("package", [])}


@pytest.mark.parametrize("path", sorted((ROOT / "kiwi").glob("fedora-*.kiwi")), ids=lambda path: path.stem)
def test_admin_password_is_declared_locked(path):
    image = yaml.safe_load(path.read_text())["image"]
    assert image["users"]["user"]["@password"] == "!"


@pytest.mark.parametrize("path", sorted((ROOT / "kiwi").glob("fedora-*.kiwi")), ids=lambda path: path.stem)
def test_image_explicitly_installs_enabled_services_and_test_prerequisites(path):
    image = yaml.safe_load(path.read_text())["image"]
    packages = {
        package["@name"]
        for group in image["packages"]
        if group.get("@type") == "image" and "@profiles" not in group
        for package in group.get("package", [])
    }
    assert {"openssh-server", "NetworkManager", "firewalld", "sudo", "python3"} <= packages


def run_hook(root, *, install_status=0):
    hook = ROOT / "kiwi/post_bootstrap.sh"
    source = hook.read_text()
    assert source.splitlines()[0] == "#!/bin/bash"
    assert "set -euo pipefail" in source
    assert hook.stat().st_mode & 0o777 == 0o755
    # Relocate only the chroot's absolute target; retain the hook's shell logic.
    relocated = source.replace("/etc/default", shlex.quote(str(root / "etc/default")))
    binary = root / "bin"
    binary.mkdir(exist_ok=True)
    install = binary / "install"
    install.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        "root = Path(os.environ['HOOK_TEST_ROOT'])\n"
        "assert sys.argv[1:] == ['-d', '-m', '0755', str(root / 'etc/default')]\n"
        "(root / 'install-called').touch()\n"
        "status = int(os.environ['HOOK_TEST_INSTALL_STATUS'])\n"
        "if status:\n"
        "    sys.exit(status)\n"
        "(root / 'etc/default').mkdir(parents=True, exist_ok=True)\n"
    )
    install.chmod(0o755)
    result = subprocess.run(  # noqa: S603 - execute the repository hook with relocated paths, without privileges
        [shutil.which("bash"), "-c", relocated],
        env={
            **os.environ,
            "PATH": str(binary),
            "HOOK_TEST_ROOT": str(root),
            "HOOK_TEST_INSTALL_STATUS": str(install_status),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert (root / "install-called").is_file()
    return result


def test_hook_seeds_grub_policy_before_system_packages_without_existing_directory():
    with tempfile.TemporaryDirectory(prefix="kiwi hook ") as temporary:
        root = Path(temporary)
        result = run_hook(root)
        assert result.returncode == 0, result.stderr
        assert (root / "etc/default/grub").read_text() == "\nGRUB_DISABLE_OS_PROBER=true\n"


def test_hook_preserves_existing_config_and_overrides_previous_flag_on_repeated_runs():
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        config = root / "etc/default/grub"
        config.parent.mkdir(parents=True)
        original = "GRUB_TIMEOUT=5\nGRUB_DISABLE_OS_PROBER=false"  # Deliberately omit the final newline.
        config.write_text(original)
        for run in (1, 2):
            result = run_hook(root)
            assert result.returncode == 0, result.stderr
            assert config.read_text() == original + "\nGRUB_DISABLE_OS_PROBER=true\n" * run


def test_hook_propagates_directory_creation_failure_without_appending_policy():
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        config = root / "etc/default/grub"
        config.parent.mkdir(parents=True)
        config.write_text("GRUB_TIMEOUT=5\n")
        result = run_hook(root, install_status=37)
        assert result.returncode == 37, result.stderr
        assert config.read_text() == "GRUB_TIMEOUT=5\n"


@pytest.fixture(
    scope="module",
    params=[release for release in FEDORA_KEYS if os.environ.get(f"KICKSTART_TEST_RPM_{release}")] or [None],
    ids=lambda release: f"fedora-{release}" if release else "no-rpm-fixture",
)
def rpm_signature_fixture(request):
    """Share isolated trust databases without repeating imports for each rejection case."""
    release = request.param
    rpmkeys_command = shutil.which("rpmkeys")
    if release is None or not rpmkeys_command:
        pytest.skip("Set KICKSTART_TEST_RPM_44/45 and provide rpmkeys for real signature rejection tests")
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)

        def rpmkeys(database, *args):
            return subprocess.run(  # noqa: S603 - fixed executable and argument list; no shell
                [
                    rpmkeys_command,
                    "--dbpath",
                    str(directory / database),
                    "--define",
                    "_pkgverify_level signature",
                    *args,
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )

        key = ROOT / f"kiwi/keys/RPM-GPG-KEY-fedora-{release}-primary"
        other = "45" if release == "44" else "44"
        assert rpmkeys("trusted", "--import", str(key)).returncode == 0
        assert rpmkeys("wrong", "--import", str(ROOT / f"kiwi/keys/RPM-GPG-KEY-fedora-{other}-primary")).returncode == 0
        signed = directory / "signed.rpm"
        shutil.copyfile(os.environ[f"KICKSTART_TEST_RPM_{release}"], signed)
        valid = rpmkeys("trusted", "--checksig", "--verbose", str(signed))
        assert valid.returncode == 0, valid.stdout + valid.stderr
        yield SimpleNamespace(directory=directory, signed=signed, rpmkeys=rpmkeys)


@pytest.mark.parametrize("case", ["wrong-key", "tampered", "unsigned"])
def test_rpm_rejects_wrong_key_unsigned_and_tampered_packages(rpm_signature_fixture, case):
    """Check authentic opt-in RPM copies, never packages installed in the host database."""
    fixture = rpm_signature_fixture
    if case == "wrong-key":
        assert fixture.rpmkeys("wrong", "--checksig", str(fixture.signed)).returncode != 0
    elif case == "tampered":
        tampered = fixture.directory / "tampered.rpm"
        data = bytearray(fixture.signed.read_bytes())
        data[-1] ^= 1
        tampered.write_bytes(data)
        assert fixture.rpmkeys("trusted", "--checksig", str(tampered)).returncode != 0
    else:
        rpmsign_command = shutil.which("rpmsign")
        if not rpmsign_command:
            pytest.skip("Provide rpmsign to strip signatures from a disposable RPM copy")
        unsigned = fixture.directory / "unsigned.rpm"
        shutil.copyfile(fixture.signed, unsigned)
        subprocess.run(  # noqa: S603 - fixed executable and argument list; no shell
            [rpmsign_command, "--delsign", str(unsigned)],
            check=True,
            capture_output=True,
            timeout=30,
        )
        assert fixture.rpmkeys("trusted", "--checksig", str(unsigned)).returncode != 0


EXPECTED_SSH_POLICY = {
    "passwordauthentication": "no",
    "kbdinteractiveauthentication": "no",
    "permitrootlogin": "no",
    "pubkeyauthentication": "yes",
}


@pytest.fixture
def listener():
    def run(command, **_kwargs):
        output = (
            "4321\n"
            if command[0] == "/usr/bin/systemctl"
            else "".join(f"{key} {value}\n" for key, value in {**EXPECTED_SSH_POLICY, "usedns": "no"}.items())
        )
        return subprocess.CompletedProcess(command, 0, output)

    with (
        patch.object(security.subprocess, "run", side_effect=run) as process,
        patch.object(Path, "samefile", autospec=True, return_value=True) as identity,
        patch.object(Path, "read_bytes", autospec=True, return_value=b"/usr/sbin/sshd\0-D\0") as cmdline,
    ):
        yield SimpleNamespace(run=process, identity=identity, cmdline=cmdline)


@pytest.mark.parametrize(
    "command",
    [
        b"/usr/sbin/sshd\x00-D\x00",
        b"sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups\x00",
        b"sshd: /usr/sbin/sshd -D [listener] 2 of 20-200 startups\x00\x00\x00",
    ],
    ids=["argv", "listener-title", "listener-title-padding"],
)
def test_hardened_default_listener_checks_systemd_proc_identity_and_contextual_policy(listener, command):
    listener.cmdline.return_value = command
    security.check_ssh("10.0.2.2 45678 10.0.2.15 22")
    listener.identity.assert_called_with(Path("/proc/4321/exe"), "/usr/sbin/sshd")
    listener.cmdline.assert_called_with(Path("/proc/4321/cmdline"))
    assert listener.run.call_args_list[0] == call(
        ["/usr/bin/systemctl", "show", "--property=MainPID", "--value", "sshd.service"],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert len(listener.run.call_args_list) == 5
    for user, invocation in zip(("admin", "root"), listener.run.call_args_list[-2:], strict=True):
        assert invocation.args[0] == [
            "/usr/sbin/sshd",
            "-T",
            "-C",
            f"user={user},addr=10.0.2.2,host=10.0.2.2,laddr=10.0.2.15,lport=22",
        ]


@pytest.mark.parametrize(
    "options",
    [
        [b"-o", b"PasswordAuthentication=yes"],
        [b"-oPermitRootLogin=yes"],
        [b"-f", b"/etc/ssh/permissive.conf"],
        [b"-f/etc/ssh/permissive.conf"],
        [b"-o", b"Include /etc/ssh/permissive.conf"],
        [b"-e"],
    ],
    ids=["password-option", "root-option", "config-separate", "config-joined", "include-option", "unknown-option"],
)
@pytest.mark.parametrize("process_title", [False, True], ids=["argv", "listener-title"])
def test_listener_overrides_fail_even_when_default_config_is_hardened(listener, options, process_title):
    argv = [b"/usr/sbin/sshd", b"-D", *options]
    command = (
        b"sshd: " + b" ".join(argv) + b" [listener] 0 of 10-100 startups\0"
        if process_title
        else b"\0".join(argv) + b"\0"
    )
    listener.cmdline.return_value = command
    with pytest.raises(security.ListenerError, match=r"^Unsupported SSH listener invocation;"):
        security.check_ssh("10.0.2.2 45678 10.0.2.15 22")
    assert listener.run.call_count == 1


def test_unsupported_listener_reports_requirement_without_disclosing_arguments(listener):
    listener.cmdline.return_value = b"/usr/sbin/sshd\0-D\0-f\0/secret-path\0"
    with (
        patch.object(security, "check_accounts"),
        patch.object(sys, "argv", ["verify-security", "10.0.2.2 45678 10.0.2.15 22"]),
        pytest.raises(SystemExit) as failure,
    ):
        security.main()
    assert "Unsupported SSH listener invocation" in str(failure.value)
    assert "without overrides (including -f/-o)" in str(failure.value)
    assert "secret" not in str(failure.value)
    assert listener.run.call_count == 1


@pytest.mark.parametrize(
    "command",
    [
        b"",
        b"\x00",
        b"/usr/sbin/sshd\x00-D",
        b"sshd: [listener]\x00",
        b"sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 start\x00",
        b"sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups -oPasswordAuthentication=yes\x00",
        b"sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups\x00-oPasswordAuthentication=yes\x00",
        b"sshd: admin [priv]\x00",
        b"/tmp/sshd\x00-D\x00",
        b"\xff\x00",
    ],
    ids=[
        "empty",
        "nul",
        "unterminated",
        "missing-command",
        "truncated-title",
        "title-option",
        "extra-argument",
        "non-listener",
        "wrong-path",
        "non-utf8",
    ],
)
def test_unrecognized_truncated_or_malformed_process_titles_fail_closed(listener, command):
    listener.cmdline.return_value = command
    with pytest.raises(security.ListenerError, match=r"^Unsupported SSH listener invocation;"):
        security.check_listener()


@pytest.mark.parametrize(
    "pid",
    ["", "0\n", "-1", "4321\n1234", "MainPID=4321", "../4321", "\uff14\uff13\uff12\uff11"],
    ids=["empty", "zero", "negative", "multiple", "property", "traversal", "unicode-digits"],
)
def test_invalid_or_absent_main_pid_fails_before_reading_proc(listener, pid):
    listener.run.side_effect = None
    listener.run.return_value = subprocess.CompletedProcess([], 0, pid)
    with pytest.raises(security.ListenerError, match=r"^Cannot resolve sshd.service MainPID$"):
        security.check_listener()
    listener.identity.assert_not_called()
    listener.cmdline.assert_not_called()


def test_wrong_executable_fails_before_reading_cmdline(listener):
    listener.identity.return_value = False
    with pytest.raises(ValueError, match="executable differs"):
        security.check_listener()
    listener.cmdline.assert_not_called()


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("run", FileNotFoundError("secret-systemctl")),
        ("run", subprocess.CalledProcessError(1, ["systemctl"], stderr="secret-error")),
        ("run", subprocess.TimeoutExpired(["systemctl"], 30, stderr="secret-timeout")),
        ("identity", FileNotFoundError("secret-exe")),
        ("identity", PermissionError("secret-exe")),
        ("cmdline", ProcessLookupError("secret-process")),
        ("cmdline", PermissionError("secret-cmdline")),
    ],
    ids=[
        "systemctl-missing",
        "systemctl-error",
        "systemctl-timeout",
        "exe-missing",
        "exe-permission",
        "process-missing",
        "cmdline-permission",
    ],
)
def test_discovery_errors_fail_closed_without_disclosing_process_data(listener, target, error):
    target = getattr(listener, target)
    target.side_effect = error
    with (
        patch.object(security, "check_accounts"),
        patch.object(sys, "argv", ["verify-security", "10.0.2.2 45678 10.0.2.15 22"]),
        contextlib.redirect_stdout(io.StringIO()) as output,
        pytest.raises(SystemExit) as failure,
    ):
        security.main()
    assert "secret" not in str(failure.value)
    assert output.getvalue() == ""


@pytest.mark.parametrize(
    "root", ["!", "!!", "*", "!locked-hash"], ids=["bang", "double-bang", "asterisk", "locked-hash"]
)
@pytest.mark.parametrize("admin", ["!", "*", "!locked-hash"], ids=["bang", "asterisk", "locked-hash"])
def test_password_checks_accept_locked_entries(root, admin):
    with (
        patch.object(Path, "read_text", return_value=f"root:{root}:x\nadmin:{admin}:x\n"),
        patch.object(security.pwd, "getpwnam"),
    ):
        security.check_accounts()


@pytest.mark.parametrize(
    "shadow",
    [
        "root:!:x\n",
        "root:!:x\nadmin::x\n",
        "root:hash:x\nadmin:!:x\n",
        "root:!:x\nadmin:hash:x\n",
        "root:!:x\nadmin:!:x\nadmin:!:x\n",
    ],
    ids=["missing-admin", "empty-admin", "unlocked-root", "unlocked-admin", "duplicate-admin"],
)
def test_password_checks_reject_invalid_shadow_entries(shadow):
    with (
        patch.object(Path, "read_text", return_value=shadow),
        patch.object(security.pwd, "getpwnam"),
        pytest.raises(ValueError, match=r"^Base root/admin passwords must be locked$"),
    ):
        security.check_accounts()


@pytest.mark.parametrize("name", ["authorized_keys", "authorized_keys2"], ids=["authorized-keys", "authorized-keys2"])
@pytest.mark.parametrize("symlink", [False, True], ids=["empty-file", "dangling-symlink"])
def test_offline_rejects_baked_keys_including_empty_files_and_dangling_symlinks(name, symlink):
    with tempfile.TemporaryDirectory() as temporary:
        home = Path(temporary)
        ssh = home / ".ssh"
        ssh.mkdir()
        with patch.object(security.pwd, "getpwall", return_value=[SimpleNamespace(pw_dir=temporary)]):
            security.check_baked_keys()
            key = ssh / name
            if symlink:
                key.symlink_to(home / "missing")
            else:
                key.touch()
            with pytest.raises(ValueError, match=r"^Base image must not contain authorized-key files$"):
                security.check_baked_keys()
            assert key.exists() or key.is_symlink()
            key.unlink()


def test_contextual_policy_checks_both_users_and_actual_guest_addresses():
    with (
        patch.object(security, "check_listener") as listener,
        patch.object(security, "sshd_config", return_value={**EXPECTED_SSH_POLICY, "usedns": "no"}) as daemon,
    ):
        security.check_ssh("10.0.2.2 45678 10.0.2.15 22")
    listener.assert_called_once_with()
    assert daemon.call_args_list == [
        call("-t"),
        call("-T"),
        *[
            call("-T", "-C", f"user={user},addr=10.0.2.2,host=10.0.2.2,laddr=10.0.2.15,lport=22")
            for user in ("admin", "root")
        ],
    ]


@pytest.mark.parametrize("user", ["admin", "root"], ids=["admin", "root"])
@pytest.mark.parametrize(
    ("key", "expected"),
    EXPECTED_SSH_POLICY.items(),
    ids=["passwordauthentication", "kbdinteractiveauthentication", "permitrootlogin", "pubkeyauthentication"],
)
@pytest.mark.parametrize("missing", [True, False], ids=["missing", "insecure"])
def test_any_insecure_or_missing_effective_setting_fails_for_either_user(user, key, expected, missing):
    value = None if missing else ("yes" if expected == "no" else "no")

    def config(*args, user=user, key=key, value=value):
        policy = {**EXPECTED_SSH_POLICY, "usedns": "no"}
        if args[0] == "-T" and "-C" in args and f"user={user}," in args[-1]:
            if value is None:
                del policy[key]
            else:
                policy[key] = value
        return policy

    with (
        patch.object(security, "check_listener"),
        patch.object(security, "sshd_config", side_effect=config),
        pytest.raises(ValueError, match=r"^Base effective SSH policy is insecure$"),
    ):
        security.check_ssh("10.0.2.2 45678 10.0.2.15 22")


@pytest.mark.parametrize(
    ("address", "expected"),
    [("10.0.2.2", "client.example"), ("10.0.2.3", "10.0.2.2")],
    ids=["forward-confirmed", "forward-mismatch"],
)
def test_dns_match_host_uses_only_forward_confirmed_reverse_name(address, expected):
    with (
        patch.object(security, "check_listener"),
        patch.object(security, "sshd_config", return_value={**EXPECTED_SSH_POLICY, "usedns": "yes"}) as daemon,
        patch.object(security.socket, "gethostbyaddr", return_value=("CLIENT.EXAMPLE", [], [])),
        patch.object(security.socket, "getaddrinfo", return_value=[(2, 1, 6, "", (address, 0))]),
    ):
        security.check_ssh("10.0.2.2 45678 10.0.2.15 22")
        assert f"host={expected}," in daemon.call_args.args[-1]


def test_ipv6_and_failed_dns_resolution_keep_guest_visible_addresses():
    with (
        patch.object(security, "check_listener"),
        patch.object(security, "sshd_config", return_value={**EXPECTED_SSH_POLICY, "usedns": "yes"}) as daemon,
        patch.object(security.socket, "gethostbyaddr", side_effect=OSError),
    ):
        security.check_ssh("fd00::2 45678 fd00::15 22")
    assert daemon.call_args.args[-1] == "user=root,addr=fd00::2,host=fd00::2,laddr=fd00::15,lport=22"


@pytest.mark.parametrize(
    "connection",
    ["", "127.0.0.1", "host 22 10.0.2.15 22", "10.0.2.2 22 10.0.2.15 0"],
    ids=["empty", "incomplete", "hostname", "zero-port"],
)
def test_missing_or_malformed_connection_fails_closed(connection):
    with pytest.raises(
        ValueError,
        match=(
            r"not enough values to unpack|does not appear to be an IPv4 or IPv6 address|"
            r"^Invalid guest SSH connection$"
        ),
    ):
        security.check_ssh(connection)


def test_daemon_effective_output_is_parsed_without_printing():
    with (
        patch.object(
            security.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, "passwordauthentication no\npermitrootlogin no\n"),
        ),
        contextlib.redirect_stdout(io.StringIO()) as output,
    ):
        assert security.sshd_config("-T") == {"passwordauthentication": "no", "permitrootlogin": "no"}
    assert output.getvalue() == ""


def test_daemon_errors_are_captured_and_not_disclosed():
    error = subprocess.CalledProcessError(1, ["sshd"], output="secret-output", stderr="secret-error")
    with (
        patch.object(security.subprocess, "run", side_effect=error) as run,
        pytest.raises(subprocess.CalledProcessError),
    ):
        security.sshd_config("-t")
    assert run.call_args.kwargs["capture_output"]
    assert run.call_args.kwargs["timeout"] == 30
    with (
        patch.object(sys, "argv", ["verify-security", "connection"]),
        patch.object(security, "check_accounts"),
        patch.object(security, "check_ssh", side_effect=error),
        contextlib.redirect_stdout(io.StringIO()) as output,
        pytest.raises(SystemExit) as failure,
    ):
        security.main()
    assert "secret" not in str(failure.value)
    assert output.getvalue() == ""


def test_offline_checks_precede_injection_and_runtime_does_not_reject_transient_key():
    with (
        patch.object(security, "check_accounts") as accounts,
        patch.object(security, "check_baked_keys") as keys,
        patch.object(security, "check_ssh") as ssh,
    ):
        with patch.object(sys, "argv", ["verify-security", "--offline"]):
            security.main()
        accounts.assert_called_once()
        keys.assert_called_once()
        ssh.assert_not_called()
        keys.reset_mock()
        with patch.object(sys, "argv", ["verify-security", "connection"]):
            security.main()
        keys.assert_not_called()
        ssh.assert_called_once_with("connection")
        with (
            patch.object(accounts, "side_effect", ValueError("secret-hash")),
            patch.object(sys, "argv", ["verify-security", "--offline"]),
            pytest.raises(SystemExit) as failure,
        ):
            security.main()
        keys.assert_not_called()
        assert "secret-hash" not in str(failure.value)
