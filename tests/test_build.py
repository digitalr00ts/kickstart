"""Exercise the build command without installing packages or creating VMs."""

import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class BuildTests(unittest.TestCase):
    def invoke(
        self,
        *,
        system="Linux",
        arch="x86_64",
        args=(),
        fail="",
        output="out with spaces",
        status="Running",
        occupied="",
        relative_output=False,
        siblings=False,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            log = directory / "commands"
            output_root = directory / output
            final = output_root / "aarch64"
            if occupied:
                output_root.mkdir(parents=True)
                if occupied in ("file", "symlink", "dangling"):
                    if occupied == "file":
                        final.write_text("user data")
                    else:
                        target = directory / "user directory"
                        if occupied == "symlink":
                            target.mkdir()
                            (target / "keep").write_text("user data")
                        final.symlink_to(target, target_is_directory=True)
                else:
                    final.mkdir()
                    if occupied != "empty":
                        (final / ".keep").write_text("user data")
            if siblings:
                output_root.mkdir(parents=True, exist_ok=True)
                (output_root / ".aarch64.user-owned").mkdir()
                (output_root / ".aarch64.user-owned/keep").write_text("user data")
                (output_root / "x86_64").mkdir()
                (output_root / "x86_64/keep").write_text("user data")
            archive = directory / "export.tar"
            with tarfile.open(archive, "w") as stream:
                for name, data in (
                    ("image with spaces.qcow2", b"disk" * 1024),
                    ("image with spaces.packages", b"kernel"),
                ):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    stream.addfile(info, io.BytesIO(data))
            if fail == "truncated":
                archive.write_bytes(archive.read_bytes()[:700])
            shim = directory / "shim"
            shim.write_text("""#!/bin/bash
name=${0##*/}
printf '%s' "$name" >> "$COMMAND_LOG"
printf ' <%s>' "$@" >> "$COMMAND_LOG"
printf '\\n' >> "$COMMAND_LOG"
case "$name" in
  uname) if [[ ${1:-} == -s ]]; then echo "$TEST_SYSTEM"; else echo "$TEST_ARCH"; fi ;;
  uv) [[ $FAIL_COMMAND != uv ]] ;;
  sudo)
    [[ $FAIL_COMMAND != kiwi ]] || exit 1
    case "$*" in
      *build-linux.sh*) echo /var/lib/kiwi-build/build.test ;;
      *export-image.sh*) cat "$EXPORT_ARCHIVE"; [[ $FAIL_COMMAND != export ]] ;;
      *'rm -rf'*) [[ $FAIL_COMMAND != cleanup ]] ;;
    esac ;;
  kiwi-ng) [[ $FAIL_COMMAND != kiwi ]] ;;
  mv)
    [[ $FAIL_COMMAND != publish ]] || exit 1
    if [[ $FAIL_COMMAND == publish-race ]]; then
      mkdir -p -- "$OUTPUT_DIR/aarch64"
      printf 'user data' > "$OUTPUT_DIR/aarch64/.keep"
    fi
    exec "$REAL_MV" "$@" ;;
  limactl)
    [[ $FAIL_COMMAND != lima ]] || exit 1
    case "$*" in
      *list*) if [[ -n $LIMA_STATUS ]]; then echo "kiwi-builder $LIMA_STATUS"; fi ;;
      *'uv sync'*) [[ $FAIL_COMMAND != uv ]] ;;
      *build-linux.sh*)
        if [[ $FAIL_COMMAND == build ]]; then
          echo 'Build staging retained at /var/lib/kiwi-build/build.failed' >&2
          exit 1
        fi
        echo /var/lib/kiwi-build/build.test ;;
      *export-image.sh*)
        if [[ $FAIL_COMMAND == race ]]; then
          mkdir -p -- "$OUTPUT_DIR/aarch64"
          printf 'user data' > "$OUTPUT_DIR/aarch64/.keep"
        fi
        cat "$EXPORT_ARCHIVE"
        [[ $FAIL_COMMAND != export ]] ;;
      *'rm -rf'*) [[ $FAIL_COMMAND != cleanup ]] ;;
    esac ;;
esac
""")
            shim.chmod(0o755)
            for name in ("uname", "uv", "sudo", "limactl", "mv"):
                (directory / name).symlink_to(shim)
            (directory / "environment/bin").mkdir(parents=True)
            (directory / "environment/bin/kiwi-ng").symlink_to(shim)
            env = {
                **os.environ,
                "PATH": f"{directory}:{os.environ['PATH']}",
                "COMMAND_LOG": str(log),
                "TEST_SYSTEM": system,
                "TEST_ARCH": arch,
                "FAIL_COMMAND": fail,
                "LIMA_STATUS": status,
                "OUTPUT_DIR": output if relative_output else str(output_root),
                "EXPORT_ARCHIVE": str(archive),
                "REAL_MV": "/bin/mv",
                "UV_PROJECT_ENVIRONMENT": str(directory / "environment"),
            }
            result = subprocess.run(  # noqa: S603 -- Run the repository build wrapper with controlled test shims.
                ["bash", str(ROOT / "scripts/build.sh"), *args],  # noqa: S607 -- Use the host Bash from PATH.
                cwd=directory,
                env=env,
                text=True,
                capture_output=True,
                timeout=10,
                check=False,
            )
            result.output_files = {
                str(path.relative_to(output_root)): path.read_bytes()
                for path in output_root.rglob("*")
                if path.is_file()
            }
            result.output_entries = sorted(path.name for path in output_root.iterdir()) if output_root.exists() else []
            result.output_symlink = final.is_symlink()
            return result, log.read_text() if log.exists() else ""

    def test_native_linux_uses_absolute_kiwi_without_sudo_uv(self):
        result, commands = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("<sync> <--group> <build> <--frozen>", commands)
        self.assertIn("/bin/kiwi-ng>", commands)
        self.assertIn("/scripts/build-linux.sh>", commands)
        self.assertIn("/bin/python>", commands)
        self.assertNotIn("sudo <uv>", commands)
        self.assertIn("out with spaces/x86_64", result.stdout)

    def test_linux_selects_requested_description_and_defaults_to_45(self):
        for args, version in (((), "45"), (("44",), "44"), (("45",), "45")):
            with self.subTest(args=args):
                result, commands = self.invoke(args=args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"<{version}> <x86_64>", commands)

    def test_macos_forwards_default_and_explicit_versions_to_assembly_helper(self):
        for args, version in (((), "45"), (("44",), "44"), (("45",), "45")):
            with self.subTest(args=args):
                result, commands = self.invoke(system="Darwin", arch="arm64", args=args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"<{version}> <aarch64>", commands)
                self.assertIn("/scripts/build-linux.sh>", commands)
                self.assertNotIn("/scripts/build.sh>", commands)

    def test_workflow_defaults_to_fedora_45_and_keeps_44_selectable(self):
        workflow = yaml.load((ROOT / ".github/workflows/build.yml").read_text(), Loader=yaml.BaseLoader)
        version = workflow["on"]["workflow_dispatch"]["inputs"]["version"]
        self.assertEqual(version["default"], "45")
        self.assertCountEqual(version["options"], ["44", "45"])
        self.assertEqual(workflow["jobs"]["build"]["env"]["FEDORA_VERSION"], "${{ inputs.version || '45' }}")
        self.assertIn("inputs.version || '45'", workflow["concurrency"]["group"])

    def test_rejects_cross_architecture_before_sync(self):
        result, commands = self.invoke(args=("44", "aarch64"))
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("uv <sync>", commands)

    def test_dependency_failure_stops_build(self):
        result, commands = self.invoke(fail="uv")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("sudo", commands)

    def test_build_failure_propagates(self):
        result, _ = self.invoke(fail="kiwi")
        self.assertNotEqual(result.returncode, 0)

    def test_macos_dependency_failure_stops_assembly(self):
        result, commands = self.invoke(system="Darwin", arch="arm64", fail="uv")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("/scripts/build-linux.sh>", commands)
        self.assertEqual(result.output_entries, [])

    def test_linux_rejects_occupied_output_before_sync(self):
        for occupied in ("nonempty", "file", "symlink", "dangling"):
            with self.subTest(occupied=occupied):
                result, commands = self.invoke(arch="aarch64", occupied=occupied)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("uv", commands)
                self.assertEqual(result.output_entries, ["aarch64"])

    def test_linux_export_and_publication_failures_retain_source(self):
        for failure in ("export", "truncated", "publish", "publish-race"):
            with self.subTest(failure=failure):
                result, commands = self.invoke(arch="aarch64", fail=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("<--> <rm>", commands)
                self.assertIn("Build staging retained", result.stderr)
                expected = {"aarch64/.keep": b"user data"} if failure == "publish-race" else {}
                self.assertEqual(result.output_files, expected)
                self.assertNotIn("Artifacts:", result.stdout)

    def test_macos_exports_from_guest_staging(self):
        result, commands = self.invoke(system="Darwin", arch="arm64")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("<kiwi-builder>", commands)
        self.assertIn("<UV_PROJECT_ENVIRONMENT=/opt/kiwi-build/.venv>", commands)
        self.assertNotIn("KIWI_LIMA_CACHE", commands)
        self.assertNotIn("<disk>", commands)
        self.assertIn("/scripts/export-image.sh> </var/lib/kiwi-build/build.test>", commands)
        self.assertEqual(commands.count("/scripts/export-image.sh>"), 1)
        self.assertNotIn("<mktemp>", commands)
        self.assertIn("out with spaces/aarch64", result.stdout)
        self.assertEqual(
            result.output_files,
            {"aarch64/image with spaces.qcow2": b"disk" * 1024, "aarch64/image with spaces.packages": b"kernel"},
        )
        self.assertEqual(result.output_entries, ["aarch64"])
        self.assertIn("<sudo> <--> <rm> <-rf> <--> </var/lib/kiwi-build/build.test>", commands)
        self.assertNotIn("Build staging retained", result.stderr)

    def test_macos_rejects_occupied_output_before_any_lima_call(self):
        for occupied in ("nonempty", "file", "symlink", "dangling"):
            with self.subTest(occupied=occupied):
                result, commands = self.invoke(system="Darwin", arch="arm64", occupied=occupied, status="Stopped")
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("limactl", commands)
                self.assertEqual(result.output_entries, ["aarch64"])
                if occupied == "file":
                    self.assertEqual(result.output_files["aarch64"], b"user data")
                elif occupied == "nonempty":
                    self.assertEqual(result.output_files["aarch64/.keep"], b"user data")
                else:
                    self.assertTrue(result.output_symlink)

    def test_macos_accepts_empty_output_directory(self):
        result, _ = self.invoke(system="Darwin", arch="arm64", occupied="empty")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.output_entries, ["aarch64"])
        self.assertEqual(len(result.output_files), 2)

    def test_macos_failures_remove_only_host_staging_and_retain_guest(self):
        for failure in ("build", "export", "truncated", "publish"):
            with self.subTest(failure=failure):
                result, commands = self.invoke(system="Darwin", arch="arm64", fail=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.output_entries, [])
                self.assertNotIn("<--> <rm>", commands)
                self.assertIn("Build staging retained", result.stderr)
                self.assertNotIn("Artifacts:", result.stdout)

    def test_macos_failure_before_assembly_removes_host_staging(self):
        for options in ({"fail": "lima"}, {"status": "Broken"}):
            with self.subTest(**options):
                result, commands = self.invoke(system="Darwin", arch="arm64", **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.output_entries, [])
                self.assertNotIn("<--> <rm>", commands)
                self.assertNotIn("Build staging retained", result.stderr)
                self.assertNotIn("Artifacts:", result.stdout)

    def test_macos_preserves_files_created_during_build(self):
        for failure in ("race", "publish-race"):
            with self.subTest(failure=failure):
                result, commands = self.invoke(system="Darwin", arch="arm64", fail=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.output_files, {"aarch64/.keep": b"user data"})
                self.assertEqual(result.output_entries, ["aarch64"])
                self.assertNotIn("<--> <rm>", commands)
                self.assertIn("Build staging retained", result.stderr)

    def test_macos_failure_preserves_unowned_siblings(self):
        result, _ = self.invoke(system="Darwin", arch="arm64", fail="truncated", siblings=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.output_files, {".aarch64.user-owned/keep": b"user data", "x86_64/keep": b"user data"})
        self.assertEqual(result.output_entries, [".aarch64.user-owned", "x86_64"])

    def test_macos_preserves_relative_custom_output_with_spaces(self):
        result, _ = self.invoke(system="Darwin", arch="arm64", relative_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.output_entries, ["aarch64"])
        self.assertEqual(len(result.output_files), 2)

    def test_macos_cleanup_failure_is_reported(self):
        result, _ = self.invoke(system="Darwin", arch="arm64", fail="cleanup")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.output_entries, ["aarch64"])
        self.assertEqual(len(result.output_files), 2)
        self.assertIn("Build staging retained", result.stderr)
        self.assertNotIn("Artifacts:", result.stdout)

    def test_missing_lima_instance_is_created(self):
        result, commands = self.invoke(system="Darwin", arch="arm64", status="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("<start> <--tty=false> <--name> <kiwi-builder>", commands)

    def test_stopped_lima_instance_is_started(self):
        result, commands = self.invoke(system="Darwin", arch="arm64", status="Stopped")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("<start> <--tty=false> <kiwi-builder>", commands)

    @unittest.skipUnless(shutil.which("tar") and shutil.which("zstd"), "Packaging requires native tar and zstd")
    def test_workflow_package_members_preserve_basenames_and_optional_manifests(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text())
        (step,) = [step for step in workflow["jobs"]["build"]["steps"] if step.get("id") == "package"]
        tar_version = subprocess.run(
            ["tar", "--version"],  # noqa: S607 -- Inspect the same native tar used by the workflow step.
            capture_output=True,
            timeout=10,
            check=True,
        ).stdout
        cases = [
            ((image,), manifests)
            for image in ("image with spaces.qcow2", "-image with spaces.qcow2")
            for manifests in ((), ("image with spaces.packages",), ("-first.packages", "second with spaces.packages"))
        ]
        cases.extend((((), ()), (("first.qcow2", "second.qcow2"), ())))
        for images, manifests in cases:
            with self.subTest(images=images, manifests=manifests), tempfile.TemporaryDirectory() as tmp:
                if len(images) == 1 and b"GNU tar" not in tar_version:
                    self.skipTest("The unchanged workflow requires GNU tar -I; BSD tar uses -I for an input-file list")
                directory = Path(tmp) / "output/aarch64"
                directory.mkdir(parents=True)
                expected = {name: f"contents of {name}\n".encode() for name in (*images, *manifests)}
                for name, contents in expected.items():
                    (directory / name).write_bytes(contents)
                (directory / "intermediate.raw").write_bytes(b"not a deliverable")
                github_output = Path(tmp) / "github output"
                github_output.touch()
                artifact = "fedora-44-aarch64-01234567"
                result = subprocess.run(  # noqa: S603 -- Execute the complete repository package step in a temporary directory.
                    ["bash", "-c", step["run"]],  # noqa: S607 -- Use host Bash, tar, zstd and Python without shims.
                    cwd=tmp,
                    env={
                        **os.environ,
                        "BUILD_ARCH": "aarch64",
                        "FEDORA_VERSION": "44",
                        "GITHUB_SHA": "0123456789abcdef",
                        "GITHUB_RUN_ID": "12345",
                        "GITHUB_OUTPUT": str(github_output),
                    },
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                archives = list(Path(tmp).glob("*.tar.zst"))
                metadata_path = Path(tmp) / "build-metadata.json"
                if len(images) != 1:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"Expected one QCOW2 in output/aarch64, found {len(images)}".encode(), result.stderr)
                    self.assertEqual(archives, [])
                    self.assertEqual(github_output.read_text(), "")
                    self.assertFalse(metadata_path.exists())
                    continue
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([path.name for path in archives], [f"{artifact}.tar.zst"])
                self.assertEqual(github_output.read_text(), f"artifact={artifact}\n")
                unpacked = subprocess.run(  # noqa: S603 -- Decompress only the archive just produced by the workflow fixture.
                    ["zstd", "-dc", str(archives[0])],  # noqa: S607 -- Use native zstd; Python need not support Zstandard.
                    capture_output=True,
                    timeout=10,
                    check=True,
                )
                with tarfile.open(fileobj=io.BytesIO(unpacked.stdout)) as archive:
                    self.assertCountEqual(archive.getnames(), expected)
                    for member in archive.getmembers():
                        self.assertTrue(member.isfile(), member.name)
                        with archive.extractfile(member) as stream:
                            self.assertEqual(stream.read(), expected[member.name])
                metadata = json.loads(metadata_path.read_text())
                self.assertEqual(metadata["image_name"], images[0])
                self.assertEqual(metadata["image_size_bytes"], len(expected[images[0]]))
                self.assertEqual(metadata["artifact_name"], artifact)
                self.assertEqual(metadata["commit_sha"], "0123456789abcdef")
                self.assertEqual(metadata["workflow_run_id"], "12345")

    def test_export_contains_only_deliverables(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "image with spaces.qcow2").write_bytes(b"disk")
            (directory / "image with spaces.packages").write_text("kernel")
            (directory / "build/image-root").mkdir(parents=True)
            (directory / "build/image-root/secret").write_text("not a deliverable")
            result = subprocess.run(  # noqa: S603 -- Run the repository exporter against a disposable fixture.
                ["bash", str(ROOT / "scripts/export-image.sh"), tmp],  # noqa: S607 -- Use the host Bash from PATH.
                capture_output=True,
                check=True,
                timeout=10,
            )
            with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
                self.assertEqual(set(archive.getnames()), {"image with spaces.qcow2", "image with spaces.packages"})

    def test_export_rejects_ambiguous_or_missing_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for count in (0, 2):
                for index in range(count):
                    (directory / f"image{index}.qcow2").touch()
                result = subprocess.run(  # noqa: S603 -- Invalid local fixtures must produce a nonzero exit status.
                    ["bash", str(ROOT / "scripts/export-image.sh"), tmp],  # noqa: S607 -- Use the host Bash from PATH.
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                self.assertNotEqual(result.returncode, 0)

    def test_lima_error_is_not_treated_as_absent(self):
        result, commands = self.invoke(system="Darwin", arch="arm64", fail="lima")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("<start>", commands)

    def test_rejects_unsupported_host(self):
        result, _ = self.invoke(system="FreeBSD")
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
