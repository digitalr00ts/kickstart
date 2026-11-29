"""Check declared image account and package policy without building an image."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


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


if __name__ == "__main__":
    unittest.main()
