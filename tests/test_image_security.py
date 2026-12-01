"""Check declared image account and package policy without building an image."""

import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("guest_security", ROOT / "molecule/default/verify-security.py")
security = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(security)


class ImageSecurityTests(unittest.TestCase):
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
