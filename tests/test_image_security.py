"""Check declared image account and package policy without building an image."""

import base64
import contextlib
import copy
import hashlib
import importlib.util
import io
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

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


class ImageSecurityTests(unittest.TestCase):
    def assert_repository_security(self, image, release):
        preferences = [item for item in image["preferences"] if "@profiles" not in item]
        self.assertEqual(len(preferences), 1)
        self.assertEqual(preferences[0]["rpm-check-signatures"], "true")
        repositories = image["repository"]
        self.assertEqual([repo["@alias"] for repo in repositories], [f"fedora-{release}", "fedora-updates"])
        for repo, expected in zip(repositories, (f"fedora-{release}", f"updates-released-f{release}"), strict=True):
            self.assertEqual(repo["@package_gpgcheck"], "true")
            self.assertEqual(repo["@sourcetype"], "metalink")
            source = repo["source"]
            url = urlsplit(source["@path"])
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", "mirrors.fedoraproject.org", "/metalink"))
            self.assertFalse(url.fragment)
            self.assertEqual(parse_qs(url.query), {"repo": [expected], "arch": ["$basearch"], "protocol": ["https"]})
            self.assertEqual(source["signing"], [{"@key": f"this://keys/RPM-GPG-KEY-fedora-{release}-primary"}])

    def test_repositories_enforce_signatures_with_release_specific_keys_and_https_metalinks(self):
        for release in FEDORA_KEYS:
            with self.subTest(release=release):
                image = yaml.safe_load((ROOT / f"kiwi/fedora-{release}.kiwi").read_text())["image"]
                self.assert_repository_security(image, release)

    def test_repository_policy_rejects_signature_bypasses_and_wrong_keys(self):
        for release in FEDORA_KEYS:
            image = yaml.safe_load((ROOT / f"kiwi/fedora-{release}.kiwi").read_text())["image"]
            for index in range(2):
                for value in (None, "false"):
                    changed = copy.deepcopy(image)
                    if value is None:
                        del changed["repository"][index]["@package_gpgcheck"]
                    else:
                        changed["repository"][index]["@package_gpgcheck"] = value
                    with (
                        self.subTest(release=release, index=index, value=value),
                        self.assertRaises((AssertionError, KeyError)),
                    ):
                        self.assert_repository_security(changed, release)
                for signing in ([], [{"@key": "this://keys/untrusted"}], [{"@key": "https://example.org/key"}]):
                    changed = copy.deepcopy(image)
                    changed["repository"][index]["source"]["signing"] = signing
                    with self.subTest(release=release, index=index, signing=signing), self.assertRaises(AssertionError):
                        self.assert_repository_security(changed, release)
            changed = copy.deepcopy(image)
            changed["preferences"][0]["rpm-check-signatures"] = "false"
            with self.subTest(release=release, global_check=False), self.assertRaises(AssertionError):
                self.assert_repository_security(changed, release)

    def test_vendored_public_keys_match_authoritative_fingerprints_and_complete_key_pins(self):
        for release, (fingerprint, digest) in FEDORA_KEYS.items():
            with self.subTest(release=release):
                key = (ROOT / f"kiwi/keys/RPM-GPG-KEY-fedora-{release}-primary").read_bytes()
                self.assertEqual(hashlib.sha256(key).hexdigest(), digest)
                lines = key.decode("ascii").splitlines()
                self.assertEqual(lines[0], "-----BEGIN PGP PUBLIC KEY BLOCK-----")
                self.assertEqual(lines[-1], "-----END PGP PUBLIC KEY BLOCK-----")
                packet = base64.b64decode(
                    "".join(line for line in lines[2:-1] if not line.startswith("=")), validate=True
                )
                # GnuPG exports these v4 public-key packets with a two-octet old-format length.
                self.assertEqual(packet[0], 0x99)
                length = int.from_bytes(packet[1:3], "big")
                self.assertEqual(packet[3], 4)
                self.assertEqual(
                    hashlib.sha1(packet[: length + 3], usedforsecurity=False).hexdigest().upper(), fingerprint
                )

    def test_os_prober_hard_dependency_is_not_excluded_from_either_profile(self):
        for release in FEDORA_KEYS:
            image = yaml.safe_load((ROOT / f"kiwi/fedora-{release}.kiwi").read_text())["image"]
            for profile in ("x86_64", "aarch64"):
                groups = [group for group in image["packages"] if group.get("@profiles", profile) == profile]
                with self.subTest(release=release, profile=profile):
                    self.assertNotIn(
                        "os-prober", {item["@name"] for group in groups for item in group.get("ignore", [])}
                    )
                    self.assertNotIn(
                        "os-prober", {item["@name"] for group in groups for item in group.get("package", [])}
                    )

    def test_admin_password_is_declared_locked(self):
        for path in sorted((ROOT / "kiwi").glob("fedora-*.kiwi")):
            with self.subTest(description=path.name):
                image = yaml.safe_load(path.read_text())["image"]
                self.assertEqual(image["users"]["user"]["@password"], "!")

    def test_image_explicitly_installs_enabled_services_and_test_prerequisites(self):
        for path in sorted((ROOT / "kiwi").glob("fedora-*.kiwi")):
            with self.subTest(description=path.name):
                image = yaml.safe_load(path.read_text())["image"]
                packages = {
                    package["@name"]
                    for group in image["packages"]
                    if group.get("@type") == "image" and "@profiles" not in group
                    for package in group.get("package", [])
                }
                self.assertTrue({"openssh-server", "NetworkManager", "firewalld", "sudo", "python3"} <= packages)


class PostBootstrapTests(unittest.TestCase):
    def run_hook(self, root, *, install_status=0):
        hook = ROOT / "kiwi/post_bootstrap.sh"
        source = hook.read_text()
        self.assertEqual(source.splitlines()[0], "#!/bin/bash")
        self.assertIn("set -euo pipefail", source)
        self.assertEqual(hook.stat().st_mode & 0o777, 0o755)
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
        self.assertTrue((root / "install-called").is_file())
        return result

    def test_hook_seeds_grub_policy_before_system_packages_without_existing_directory(self):
        with tempfile.TemporaryDirectory(prefix="kiwi hook ") as temporary:
            root = Path(temporary)
            result = self.run_hook(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "etc/default/grub").read_text(), "\nGRUB_DISABLE_OS_PROBER=true\n")

    def test_hook_preserves_existing_config_and_overrides_previous_flag_on_repeated_runs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "etc/default/grub"
            config.parent.mkdir(parents=True)
            original = "GRUB_TIMEOUT=5\nGRUB_DISABLE_OS_PROBER=false"  # Deliberately omit the final newline.
            config.write_text(original)
            for run in (1, 2):
                result = self.run_hook(root)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(config.read_text(), original + "\nGRUB_DISABLE_OS_PROBER=true\n" * run)

    def test_hook_propagates_directory_creation_failure_without_appending_policy(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "etc/default/grub"
            config.parent.mkdir(parents=True)
            config.write_text("GRUB_TIMEOUT=5\n")
            result = self.run_hook(root, install_status=37)
            self.assertEqual(result.returncode, 37, result.stderr)
            self.assertEqual(config.read_text(), "GRUB_TIMEOUT=5\n")


class PackageSignatureTests(unittest.TestCase):
    def test_rpm_rejects_wrong_key_unsigned_and_tampered_packages(self):
        """Opt in with KICKSTART_TEST_RPM_44/45 pointing to authentic signed RPMs.

        Use isolated RPM databases and copies; never install packages or touch the host RPM database.
        This tests RPM trust, not a KIWI/DNF transaction or an image build.
        """
        fixtures = {
            release: os.environ[f"KICKSTART_TEST_RPM_{release}"]
            for release in FEDORA_KEYS
            if os.environ.get(f"KICKSTART_TEST_RPM_{release}")
        }
        rpmkeys_command = shutil.which("rpmkeys")
        rpmsign_command = shutil.which("rpmsign")
        if not fixtures or not rpmkeys_command:
            self.skipTest("Set KICKSTART_TEST_RPM_44/45 and provide rpmkeys for real signature rejection tests")
        for release, fixture in fixtures.items():
            with self.subTest(release=release), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)

                def rpmkeys(database, *args, directory=directory):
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
                self.assertEqual(rpmkeys("trusted", "--import", str(key)).returncode, 0)
                self.assertEqual(
                    rpmkeys(
                        "wrong", "--import", str(ROOT / f"kiwi/keys/RPM-GPG-KEY-fedora-{other}-primary")
                    ).returncode,
                    0,
                )
                signed = directory / "signed.rpm"
                shutil.copyfile(fixture, signed)
                valid = rpmkeys("trusted", "--checksig", "--verbose", str(signed))
                self.assertEqual(valid.returncode, 0, valid.stdout + valid.stderr)
                self.assertNotEqual(rpmkeys("wrong", "--checksig", str(signed)).returncode, 0)

                tampered = directory / "tampered.rpm"
                data = bytearray(signed.read_bytes())
                data[-1] ^= 1
                tampered.write_bytes(data)
                self.assertNotEqual(rpmkeys("trusted", "--checksig", str(tampered)).returncode, 0)
                with self.subTest(case="unsigned"):
                    if not rpmsign_command:
                        self.skipTest("Provide rpmsign to strip signatures from a disposable RPM copy")
                    unsigned = directory / "unsigned.rpm"
                    shutil.copyfile(signed, unsigned)
                    subprocess.run(  # noqa: S603 - fixed executable and argument list; no shell
                        [rpmsign_command, "--delsign", str(unsigned)],
                        check=True,
                        capture_output=True,
                        timeout=30,
                    )
                    self.assertNotEqual(rpmkeys("trusted", "--checksig", str(unsigned)).returncode, 0)


class GuestSecurityTests(unittest.TestCase):
    def test_password_checks_reject_missing_empty_unlocked_and_duplicate_entries(self):
        for root in ("!", "!!", "*", "!locked-hash"):
            for admin in ("!", "*", "!locked-hash"):
                with (
                    self.subTest(root=root, admin=admin),
                    patch.object(Path, "read_text", return_value=f"root:{root}:x\nadmin:{admin}:x\n"),
                    patch.object(security.pwd, "getpwnam"),
                ):
                    security.check_accounts()
        for shadow in (
            "root:!:x\n",
            "root:!:x\nadmin::x\n",
            "root:hash:x\nadmin:!:x\n",
            "root:!:x\nadmin:hash:x\n",
            "root:!:x\nadmin:!:x\nadmin:!:x\n",
        ):
            with (
                self.subTest(shadow=shadow),
                patch.object(Path, "read_text", return_value=shadow),
                patch.object(security.pwd, "getpwnam"),
                self.assertRaises(ValueError),
            ):
                security.check_accounts()

    def test_offline_rejects_baked_keys_including_empty_files_and_dangling_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            ssh = home / ".ssh"
            ssh.mkdir()
            with patch.object(security.pwd, "getpwall", return_value=[SimpleNamespace(pw_dir=temporary)]):
                security.check_baked_keys()
                for name in ("authorized_keys", "authorized_keys2"):
                    for symlink in (False, True):
                        with self.subTest(name=name, symlink=symlink):
                            key = ssh / name
                            if symlink:
                                key.symlink_to(home / "missing")
                            else:
                                key.touch()
                            with self.assertRaises(ValueError):
                                security.check_baked_keys()
                            self.assertTrue(key.exists() or key.is_symlink())
                            key.unlink()

    def test_contextual_policy_checks_both_users_and_actual_guest_addresses(self):
        with patch.object(security, "sshd_config", return_value={**security.POLICY, "usedns": "no"}) as daemon:
            security.check_ssh("10.0.2.2 45678 10.0.2.15 22")
        self.assertEqual(
            daemon.call_args_list,
            [
                unittest.mock.call("-t"),
                unittest.mock.call("-T"),
                *[
                    unittest.mock.call("-T", "-C", f"user={user},addr=10.0.2.2,host=10.0.2.2,laddr=10.0.2.15,lport=22")
                    for user in ("admin", "root")
                ],
            ],
        )

    def test_any_insecure_or_missing_effective_setting_fails_for_either_user(self):
        for user in ("admin", "root"):
            for key in security.POLICY:
                for value in (None, "yes" if security.POLICY[key] == "no" else "no"):

                    def config(*args, user=user, key=key, value=value):
                        policy = dict(security.POLICY)
                        if args[0] == "-T" and "-C" in args and f"user={user}," in args[-1]:
                            policy[key] = value
                        return policy

                    with (
                        self.subTest(user=user, key=key, value=value),
                        patch.object(security, "sshd_config", side_effect=config),
                        self.assertRaises(ValueError),
                    ):
                        security.check_ssh("10.0.2.2 45678 10.0.2.15 22")

    def test_dns_match_host_uses_only_forward_confirmed_reverse_name(self):
        for address, expected in (("10.0.2.2", "client.example"), ("10.0.2.3", "10.0.2.2")):
            with (
                self.subTest(address=address),
                patch.object(security, "sshd_config", return_value={**security.POLICY, "usedns": "yes"}) as daemon,
                patch.object(security.socket, "gethostbyaddr", return_value=("CLIENT.EXAMPLE", [], [])),
                patch.object(security.socket, "getaddrinfo", return_value=[(2, 1, 6, "", (address, 0))]),
            ):
                security.check_ssh("10.0.2.2 45678 10.0.2.15 22")
                self.assertIn(f"host={expected},", daemon.call_args.args[-1])

    def test_ipv6_and_failed_dns_resolution_keep_guest_visible_addresses(self):
        with (
            patch.object(security, "sshd_config", return_value={**security.POLICY, "usedns": "yes"}) as daemon,
            patch.object(security.socket, "gethostbyaddr", side_effect=OSError),
        ):
            security.check_ssh("fd00::2 45678 fd00::15 22")
        self.assertEqual(daemon.call_args.args[-1], "user=root,addr=fd00::2,host=fd00::2,laddr=fd00::15,lport=22")

    def test_missing_or_malformed_connection_fails_closed(self):
        for connection in ("", "127.0.0.1", "host 22 10.0.2.15 22", "10.0.2.2 22 10.0.2.15 0"):
            with self.subTest(connection=connection), self.assertRaises(ValueError):
                security.check_ssh(connection)

    def test_daemon_effective_output_is_parsed_without_printing(self):
        with (
            patch.object(
                security.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, "passwordauthentication no\npermitrootlogin no\n"),
            ),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(security.sshd_config("-T"), {"passwordauthentication": "no", "permitrootlogin": "no"})
        self.assertEqual(output.getvalue(), "")

    def test_daemon_errors_are_captured_and_not_disclosed(self):
        error = subprocess.CalledProcessError(1, ["sshd"], output="secret-output", stderr="secret-error")
        with (
            patch.object(security.subprocess, "run", side_effect=error) as run,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            security.sshd_config("-t")
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertEqual(run.call_args.kwargs["timeout"], 30)
        with (
            patch.object(sys, "argv", ["verify-security", "connection"]),
            patch.object(security, "check_accounts"),
            patch.object(security, "check_ssh", side_effect=error),
            contextlib.redirect_stdout(io.StringIO()) as output,
            self.assertRaises(SystemExit) as failure,
        ):
            security.main()
        self.assertNotIn("secret", str(failure.exception))
        self.assertEqual(output.getvalue(), "")

    def test_offline_checks_precede_injection_and_runtime_does_not_reject_transient_key(self):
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
                self.assertRaises(SystemExit) as failure,
            ):
                security.main()
            keys.assert_not_called()
            self.assertNotIn("secret-hash", str(failure.exception))


if __name__ == "__main__":
    unittest.main()
