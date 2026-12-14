"""Exercise archive validation without downloading images or starting QEMU."""

import contextlib
import importlib.util
import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("extract_image", Path(__file__).with_name("extract-image.py"))
extract_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(extract_image)


class ArchiveTests(unittest.TestCase):
    @staticmethod
    def stream(members):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            for name, kind in members:
                member = tarfile.TarInfo(name)
                member.type = kind
                if kind == tarfile.REGTYPE:
                    member.size = 4
                    archive.addfile(member, io.BytesIO(b"test"))
                else:
                    member.linkname = "/tmp/target"  # noqa: S108 -- Malicious archive metadata, never a host file.
                    archive.addfile(member)
        stream.seek(0)
        return stream

    def extract(self, members):
        stream = self.stream(members)
        with tempfile.TemporaryDirectory() as directory:
            image = extract_image.extract_stream(stream, Path(directory) / "extracted")
            return image.name, image.read_bytes()

    def test_image_with_optional_manifest(self):
        self.assertEqual(
            self.extract([("image.qcow2", tarfile.REGTYPE), ("image.packages", tarfile.REGTYPE)]),
            ("image.qcow2", b"test"),
        )

    def test_reject_unsafe_names_and_types(self):
        for name, kind in [
            ("../image.qcow2", tarfile.REGTYPE),
            ("/image.qcow2", tarfile.REGTYPE),
            ("dir/image.qcow2", tarfile.REGTYPE),
            ("dir\\image.qcow2", tarfile.REGTYPE),
            ("image\nINJECT=value.qcow2", tarfile.REGTYPE),
            ("image.qcow2", tarfile.SYMTYPE),
            ("image.qcow2", tarfile.LNKTYPE),
            ("image.qcow2", tarfile.CHRTYPE),
            ("unexpected.sh", tarfile.REGTYPE),
        ]:
            with self.subTest(name=name, kind=kind), self.assertRaises(ValueError):
                self.extract([(name, kind)])

    def test_reject_multiple_images(self):
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.extract([("one.qcow2", tarfile.REGTYPE), ("two.qcow2", tarfile.REGTYPE)])

    def test_reject_missing_image(self):
        with self.assertRaisesRegex(ValueError, "no QCOW2"):
            self.extract([("image.packages", tarfile.REGTYPE)])


class ArchiveMainTests(unittest.TestCase):
    """Run main with real tar streams and a mocked decompressor process."""

    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(directory))
        self.artifacts = Path("artifacts")
        self.artifacts.mkdir()
        self.archive = self.artifacts / "image.tar.zst"
        self.archive.touch()
        self.env = Path(directory) / "github-env"
        self.env.write_text("EXISTING=value\n", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {"GITHUB_ENV": str(self.env)}))
        self.process = Mock()
        self.process.stdout = ArchiveTests.stream([("image.qcow2", tarfile.REGTYPE)])
        self.addCleanup(self.process.stdout.close)
        self.process.wait.return_value = 0
        self.process.poll.return_value = 0
        self.popen = self.enterContext(patch.object(extract_image.subprocess, "Popen", return_value=self.process))

    def assert_env_unchanged(self):
        self.assertEqual(self.env.read_text(encoding="utf-8"), "EXISTING=value\n")

    def test_success_appends_resolved_image_only_after_decompressor_success(self):
        def wait():
            self.assert_env_unchanged()
            return 0

        self.process.wait.side_effect = wait
        extract_image.main()
        image = (self.artifacts / "extracted/image.qcow2").resolve()
        self.assertEqual(image.read_bytes(), b"test")
        self.assertEqual(self.env.read_text(encoding="utf-8"), f"EXISTING=value\nIMAGE_PATH={image}\n")
        self.popen.assert_called_once_with(
            ["zstd", "-dc", "--", str(self.archive)],
            stdout=subprocess.PIPE,
        )
        self.process.wait.assert_called_once_with()
        self.process.kill.assert_not_called()
        self.assertTrue(self.process.stdout.closed)

    def test_readable_tar_does_not_mask_nonzero_zstd_exit(self):
        self.process.wait.return_value = 1
        self.process.poll.return_value = 1
        with self.assertRaisesRegex(ValueError, "Archive decompression failed"):
            extract_image.main()
        self.assertEqual((self.artifacts / "extracted/image.qcow2").read_bytes(), b"test")
        self.process.wait.assert_called_once_with()
        self.process.kill.assert_not_called()
        self.assertTrue(self.process.stdout.closed)
        self.assert_env_unchanged()

    def test_extraction_failure_kills_and_reaps_running_child_without_publishing(self):
        self.process.stdout.close()
        self.process.stdout = ArchiveTests.stream([("../image.qcow2", tarfile.REGTYPE)])
        self.addCleanup(self.process.stdout.close)
        self.process.poll.return_value = None
        with self.assertRaisesRegex(ValueError, "Unsafe or unexpected"):
            extract_image.main()
        self.assertEqual(self.process.method_calls, [("poll", (), {}), ("kill", (), {}), ("wait", (), {})])
        self.assertTrue(self.process.stdout.closed)
        self.assert_env_unchanged()

    def test_archive_count_errors_do_not_start_decompressor_or_publish(self):
        self.archive.unlink()
        for count in (0, 2):
            with self.subTest(count=count):
                for index in range(count):
                    (self.artifacts / f"image-{index}.tar.zst").touch()
                with self.assertRaisesRegex(ValueError, f"Expected exactly one archive, found {count}"):
                    extract_image.main()
                self.popen.assert_not_called()
                self.assertFalse((self.artifacts / "extracted").exists())
                self.assert_env_unchanged()


if __name__ == "__main__":
    unittest.main()
