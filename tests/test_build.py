"""Exercise the build command without installing packages or creating VMs."""

import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def invoke(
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
        checkout = directory / "checkout"
        scripts = checkout / "scripts"
        scripts.mkdir(parents=True)
        shutil.copy2(ROOT / "scripts/build.sh", scripts / "build.sh")
        for name in ("kiwi", "lima"):
            shutil.copytree(ROOT / name, checkout / name)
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
    [[ $1 == -- ]] || exit 98
    shift
    exec "$@" ;;
  build-linux.sh)
    [[ $FAIL_COMMAND != kiwi ]] || exit 1
    echo /var/lib/kiwi-build/build.test ;;
  export-image.sh)
    [[ $1 == /var/lib/kiwi-build/build.test ]] || exit 98
    cat "$EXPORT_ARCHIVE"
    [[ $FAIL_COMMAND != export ]] ;;
  rm)
    if [[ $* == '-rf -- /var/lib/kiwi-build/build.test' ]]; then
      [[ $FAIL_COMMAND != cleanup ]]
    else
      [[ $# == 3 && $1 == -rf && $2 == -- ]] || exit 98
      [[ $3 == "$TEST_OUTPUT_ROOT"/.aarch64.* || $3 == "$TEST_OUTPUT_ROOT"/.x86_64.* ]] || exit 98
      exec /bin/rm "$@"
    fi ;;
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
        for name in ("uname", "uv", "sudo", "limactl", "mv", "rm"):
            (directory / name).symlink_to(shim)
        for name in ("build-linux.sh", "export-image.sh"):
            (scripts / name).symlink_to(shim)
        env = {
            **os.environ,
            "PATH": f"{directory}:{os.environ['PATH']}",
            "HOME": str(directory),
            "COMMAND_LOG": str(log),
            "TEST_SYSTEM": system,
            "TEST_ARCH": arch,
            "FAIL_COMMAND": fail,
            "LIMA_STATUS": status,
            "OUTPUT_DIR": output if relative_output else str(output_root),
            "EXPORT_ARCHIVE": str(archive),
            "TEST_OUTPUT_ROOT": str(output_root),
            "REAL_MV": "/bin/mv",
            "UV_PROJECT_ENVIRONMENT": str(directory / "environment"),
        }
        result = subprocess.run(  # noqa: S603 -- Run the repository build wrapper with controlled test shims.
            ["bash", str(scripts / "build.sh"), *args],  # noqa: S607 -- Use the host Bash from PATH.
            cwd=directory,
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        result.output_files = {
            str(path.relative_to(output_root)): path.read_bytes() for path in output_root.rglob("*") if path.is_file()
        }
        result.output_entries = sorted(path.name for path in output_root.iterdir()) if output_root.exists() else []
        result.output_symlink = final.is_symlink()
        return result, log.read_text() if log.exists() else ""


def test_native_linux_uses_absolute_kiwi_without_sudo_uv():
    result, commands = invoke()
    assert result.returncode == 0, result.stderr
    assert "<sync> <--group> <build> <--frozen>" in commands
    assert "/bin/kiwi-ng>" in commands
    assert "/scripts/build-linux.sh>" in commands
    assert "/bin/python>" in commands
    assert "sudo <uv>" not in commands
    assert "out with spaces/x86_64" in result.stdout
    assert "<45> <x86_64>" in commands
    assert result.output_files == {
        "x86_64/image with spaces.qcow2": b"disk" * 1024,
        "x86_64/image with spaces.packages": b"kernel",
    }
    assert "rm <-rf> <--> </var/lib/kiwi-build/build.test>" in commands


@pytest.mark.parametrize(("args", "version"), [(("44",), "44"), (("45",), "45")], ids=["44-44", "45-45"])
def test_linux_selects_requested_description(args, version):
    result, commands = invoke(args=args)
    assert result.returncode == 0, result.stderr
    assert f"<{version}> <x86_64>" in commands


@pytest.mark.parametrize(("args", "version"), [(("44",), "44"), (("45",), "45")], ids=["44-44", "45-45"])
def test_macos_forwards_explicit_versions_to_assembly_helper(args, version):
    result, commands = invoke(system="Darwin", arch="arm64", args=args)
    assert result.returncode == 0, result.stderr
    assert f"<{version}> <aarch64>" in commands
    assert "/scripts/build-linux.sh>" in commands
    assert "/scripts/build.sh>" not in commands


def test_rejects_cross_architecture_before_sync():
    result, commands = invoke(args=("44", "aarch64"))
    assert result.returncode != 0
    assert "uv <sync>" not in commands


def test_dependency_failure_stops_build():
    result, commands = invoke(fail="uv")
    assert result.returncode != 0
    assert "/scripts/build-linux.sh>" not in commands
    assert "build-linux.sh <" not in commands


def test_build_failure_propagates():
    result, _ = invoke(fail="kiwi")
    assert result.returncode != 0


def test_macos_dependency_failure_stops_assembly():
    result, commands = invoke(system="Darwin", arch="arm64", fail="uv")
    assert result.returncode != 0
    assert "/scripts/build-linux.sh>" not in commands
    assert result.output_entries == []


@pytest.mark.parametrize(
    "occupied", ["nonempty", "file", "symlink", "dangling"], ids=["nonempty", "file", "symlink", "dangling"]
)
def test_linux_rejects_occupied_output_before_sync(occupied):
    result, commands = invoke(arch="aarch64", occupied=occupied)
    assert result.returncode != 0
    assert "uv" not in commands
    assert result.output_entries == ["aarch64"]


@pytest.mark.parametrize(
    "failure",
    ["export", "truncated", "publish", "publish-race"],
    ids=["export", "truncated", "publish", "publish-race"],
)
def test_linux_export_and_publication_failures_retain_source(failure):
    result, commands = invoke(arch="aarch64", fail=failure)
    assert result.returncode != 0
    assert "rm <-rf> <--> </var/lib/kiwi-build/build.test>" not in commands
    assert "Build staging retained" in result.stderr
    expected = {"aarch64/.keep": b"user data"} if failure == "publish-race" else {}
    assert result.output_files == expected
    assert "Artifacts:" not in result.stdout


def test_macos_forwards_default_version_and_exports_from_guest_staging():
    result, commands = invoke(system="Darwin", arch="arm64")
    assert result.returncode == 0, result.stderr
    assert "<45> <aarch64>" in commands
    assert "/scripts/build-linux.sh>" in commands
    assert "/scripts/build.sh>" not in commands
    assert "<kiwi-builder>" in commands
    assert "<UV_PROJECT_ENVIRONMENT=/opt/kiwi-build/.venv>" in commands
    assert "/scripts/export-image.sh> </var/lib/kiwi-build/build.test>" in commands
    assert commands.count("/scripts/export-image.sh>") == 1
    assert "out with spaces/aarch64" in result.stdout
    assert result.output_files == {
        "aarch64/image with spaces.qcow2": b"disk" * 1024,
        "aarch64/image with spaces.packages": b"kernel",
    }
    assert result.output_entries == ["aarch64"]
    assert "<sudo> <--> <rm> <-rf> <--> </var/lib/kiwi-build/build.test>" in commands
    assert "Build staging retained" not in result.stderr


@pytest.mark.parametrize(
    "occupied", ["nonempty", "file", "symlink", "dangling"], ids=["nonempty", "file", "symlink", "dangling"]
)
def test_macos_rejects_occupied_output_before_any_lima_call(occupied):
    result, commands = invoke(system="Darwin", arch="arm64", occupied=occupied, status="Stopped")
    assert result.returncode != 0
    assert "limactl" not in commands
    assert result.output_entries == ["aarch64"]
    if occupied == "file":
        assert result.output_files["aarch64"] == b"user data"
    elif occupied == "nonempty":
        assert result.output_files["aarch64/.keep"] == b"user data"
    else:
        assert result.output_symlink


def test_macos_accepts_empty_output_directory():
    result, _ = invoke(system="Darwin", arch="arm64", occupied="empty")
    assert result.returncode == 0, result.stderr
    assert result.output_entries == ["aarch64"]
    assert len(result.output_files) == 2


@pytest.mark.parametrize(
    "failure", ["build", "export", "truncated", "publish"], ids=["build", "export", "truncated", "publish"]
)
def test_macos_failures_remove_only_host_staging_and_retain_guest(failure):
    result, commands = invoke(system="Darwin", arch="arm64", fail=failure)
    assert result.returncode != 0
    assert result.output_entries == []
    assert "<--> <rm>" not in commands
    assert "Build staging retained" in result.stderr
    assert "Artifacts:" not in result.stdout


@pytest.mark.parametrize("options", [{"fail": "lima"}, {"status": "Broken"}], ids=["lima", "Broken"])
def test_macos_failure_before_assembly_removes_host_staging(options):
    result, commands = invoke(system="Darwin", arch="arm64", **options)
    assert result.returncode != 0
    assert result.output_entries == []
    assert "<--> <rm>" not in commands
    assert "Build staging retained" not in result.stderr
    assert "Artifacts:" not in result.stdout
    if options.get("fail") == "lima":
        assert "<start>" not in commands


@pytest.mark.parametrize("failure", ["race", "publish-race"], ids=["race", "publish-race"])
def test_macos_preserves_files_created_during_build(failure):
    result, commands = invoke(system="Darwin", arch="arm64", fail=failure)
    assert result.returncode != 0
    assert result.output_files == {"aarch64/.keep": b"user data"}
    assert result.output_entries == ["aarch64"]
    assert "<--> <rm>" not in commands
    assert "Build staging retained" in result.stderr


def test_macos_failure_preserves_unowned_siblings():
    result, _ = invoke(system="Darwin", arch="arm64", fail="truncated", siblings=True)
    assert result.returncode != 0
    assert result.output_files == {".aarch64.user-owned/keep": b"user data", "x86_64/keep": b"user data"}
    assert result.output_entries == [".aarch64.user-owned", "x86_64"]


def test_macos_preserves_relative_custom_output_with_spaces():
    result, _ = invoke(system="Darwin", arch="arm64", relative_output=True)
    assert result.returncode == 0, result.stderr
    assert result.output_entries == ["aarch64"]
    assert len(result.output_files) == 2


def test_macos_cleanup_failure_is_reported():
    result, _ = invoke(system="Darwin", arch="arm64", fail="cleanup")
    assert result.returncode != 0
    assert result.output_entries == ["aarch64"]
    assert len(result.output_files) == 2
    assert "Build staging retained" in result.stderr
    assert "Artifacts:" not in result.stdout


def test_missing_lima_instance_is_created():
    result, commands = invoke(system="Darwin", arch="arm64", status="")
    assert result.returncode == 0, result.stderr
    assert "<start> <--tty=false> <--name> <kiwi-builder>" in commands


def test_stopped_lima_instance_is_started():
    result, commands = invoke(system="Darwin", arch="arm64", status="Stopped")
    assert result.returncode == 0, result.stderr
    assert "<start> <--tty=false> <kiwi-builder>" in commands


@pytest.fixture(scope="module")
def tar_version():
    return subprocess.run(
        ["tar", "--version"],  # noqa: S607 -- Inspect the same native tar used by the workflow step.
        capture_output=True,
        timeout=10,
        check=True,
    ).stdout


@pytest.mark.skipif(not (shutil.which("tar") and shutil.which("zstd")), reason="Packaging requires native tar and zstd")
@pytest.mark.parametrize(
    ("images", "manifests"),
    [
        pytest.param(("image with spaces.qcow2",), (), id="spaces-no-manifest"),
        pytest.param(("image with spaces.qcow2",), ("image with spaces.packages",), id="spaces-one-manifest"),
        pytest.param(
            ("image with spaces.qcow2",),
            ("-first.packages", "second with spaces.packages"),
            id="spaces-multiple-manifests",
        ),
        pytest.param(("-image with spaces.qcow2",), (), id="leading-dash-no-manifest"),
        pytest.param(("-image with spaces.qcow2",), ("image with spaces.packages",), id="leading-dash-one-manifest"),
        pytest.param(
            ("-image with spaces.qcow2",),
            ("-first.packages", "second with spaces.packages"),
            id="leading-dash-multiple-manifests",
        ),
        pytest.param((), (), id="missing-image"),
        pytest.param(("first.qcow2", "second.qcow2"), (), id="ambiguous-image"),
    ],
)
def test_workflow_package_members_preserve_basenames_and_optional_manifests(images, manifests, tar_version):
    workflow = yaml.safe_load((ROOT / ".github/workflows/build.yml").read_text())
    (step,) = [step for step in workflow["jobs"]["build"]["steps"] if step.get("id") == "package"]

    with tempfile.TemporaryDirectory() as tmp:
        if len(images) == 1 and b"GNU tar" not in tar_version:
            pytest.skip("The unchanged workflow requires GNU tar -I; BSD tar uses -I for an input-file list")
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
            assert result.returncode != 0
            assert f"Expected one QCOW2 in output/aarch64, found {len(images)}".encode() in result.stderr
            assert archives == []
            assert github_output.read_text() == ""
            assert not metadata_path.exists()
            return
        assert result.returncode == 0, result.stderr
        assert [path.name for path in archives] == [f"{artifact}.tar.zst"]
        assert github_output.read_text() == f"artifact={artifact}\n"
        unpacked = subprocess.run(  # noqa: S603 -- Decompress only the archive just produced by the workflow fixture.
            ["zstd", "-dc", str(archives[0])],  # noqa: S607 -- Use native zstd; Python need not support Zstandard.
            capture_output=True,
            timeout=10,
            check=True,
        )
        with tarfile.open(fileobj=io.BytesIO(unpacked.stdout)) as archive:
            assert Counter(archive.getnames()) == Counter(expected.keys())
            for member in archive.getmembers():
                assert member.isfile(), member.name
                with archive.extractfile(member) as stream:
                    assert stream.read() == expected[member.name]
        metadata = json.loads(metadata_path.read_text())
        assert metadata["image_name"] == images[0]
        assert metadata["image_size_bytes"] == len(expected[images[0]])
        assert metadata["artifact_name"] == artifact
        assert metadata["commit_sha"] == "0123456789abcdef"
        assert metadata["workflow_run_id"] == "12345"


def test_export_contains_only_deliverables():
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
            assert set(archive.getnames()) == {"image with spaces.qcow2", "image with spaces.packages"}


@pytest.mark.parametrize("count", [0, 2], ids=["missing", "ambiguous"])
def test_export_rejects_ambiguous_or_missing_image(count):
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for index in range(count):
            (directory / f"image{index}.qcow2").touch()
        result = subprocess.run(  # noqa: S603 -- Invalid local fixtures must produce a nonzero exit status.
            ["bash", str(ROOT / "scripts/export-image.sh"), tmp],  # noqa: S607 -- Use the host Bash from PATH.
            capture_output=True,
            timeout=10,
            check=False,
        )
        assert result.returncode != 0


def test_rejects_unsupported_host():
    result, _ = invoke(system="FreeBSD")
    assert result.returncode != 0
