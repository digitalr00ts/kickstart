"""Exercise archive validation without downloading images or starting QEMU."""

import contextlib
import importlib.util
import io
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

spec = importlib.util.spec_from_file_location("extract_image", Path(__file__).with_name("extract-image.py"))
extract_image = importlib.util.module_from_spec(spec)
spec.loader.exec_module(extract_image)


def stream(members):
    source = io.BytesIO()
    with tarfile.open(fileobj=source, mode="w") as archive:
        for name, kind in members:
            member = tarfile.TarInfo(name)
            member.type = kind
            if kind == tarfile.REGTYPE:
                member.size = 4
                archive.addfile(member, io.BytesIO(b"test"))
            else:
                member.linkname = "/tmp/target"  # noqa: S108 -- Malicious archive metadata, never a host file.
                archive.addfile(member)
    source.seek(0)
    return source


def extract(members):
    with stream(members) as source, tempfile.TemporaryDirectory() as directory:
        image = extract_image.extract_stream(source, Path(directory) / "extracted")
        return image.name, image.read_bytes()


def test_image_with_optional_manifest():
    assert extract([("image.qcow2", tarfile.REGTYPE), ("image.packages", tarfile.REGTYPE)]) == (
        "image.qcow2",
        b"test",
    )


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        pytest.param("../image.qcow2", tarfile.REGTYPE, id="parent-traversal"),
        pytest.param("/image.qcow2", tarfile.REGTYPE, id="absolute-path"),
        pytest.param("dir/image.qcow2", tarfile.REGTYPE, id="nested-path"),
        pytest.param("dir\\image.qcow2", tarfile.REGTYPE, id="backslash-path"),
        pytest.param("image\nINJECT=value.qcow2", tarfile.REGTYPE, id="env-injection"),
        pytest.param("image.qcow2", tarfile.SYMTYPE, id="symlink"),
        pytest.param("image.qcow2", tarfile.LNKTYPE, id="hardlink"),
        pytest.param("image.qcow2", tarfile.CHRTYPE, id="character-device"),
        pytest.param("unexpected.sh", tarfile.REGTYPE, id="unexpected-extension"),
    ],
)
def test_reject_unsafe_names_and_types(name, kind):
    with pytest.raises(ValueError, match="Unsafe or unexpected"):
        extract([(name, kind)])


def test_reject_multiple_images():
    with pytest.raises(ValueError, match="exactly one"):
        extract([("one.qcow2", tarfile.REGTYPE), ("two.qcow2", tarfile.REGTYPE)])


def test_reject_missing_image():
    with pytest.raises(ValueError, match="no QCOW2"):
        extract([("image.packages", tarfile.REGTYPE)])


@pytest.fixture
def main_context():
    """Restore process patches, streams, environment and cwd before removing files."""
    with contextlib.ExitStack() as stack:
        directory = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(contextlib.chdir(directory))
        artifacts = Path("artifacts")
        artifacts.mkdir()
        archive = artifacts / "image.tar.zst"
        archive.touch()
        env = Path(directory) / "github-env"
        env.write_text("EXISTING=value\n", encoding="utf-8")
        stack.enter_context(patch.dict(os.environ, {"GITHUB_ENV": str(env)}))
        process = Mock()
        process.stdout = stack.enter_context(stream([("image.qcow2", tarfile.REGTYPE)]))
        process.wait.return_value = 0
        process.poll.return_value = 0
        popen = stack.enter_context(patch.object(extract_image.subprocess, "Popen", return_value=process))
        yield SimpleNamespace(artifacts=artifacts, archive=archive, env=env, process=process, popen=popen)


def test_success_appends_resolved_image_only_after_decompressor_success(main_context):
    ctx = main_context

    def wait():
        assert ctx.env.read_text(encoding="utf-8") == "EXISTING=value\n"
        return 0

    ctx.process.wait.side_effect = wait
    extract_image.main()
    image = (ctx.artifacts / "extracted/image.qcow2").resolve()
    assert image.read_bytes() == b"test"
    assert ctx.env.read_text(encoding="utf-8") == f"EXISTING=value\nIMAGE_PATH={image}\n"
    ctx.popen.assert_called_once_with(
        ["zstd", "-dc", "--", str(ctx.archive)],
        stdout=subprocess.PIPE,
    )
    ctx.process.wait.assert_called_once_with()
    ctx.process.kill.assert_not_called()
    assert ctx.process.stdout.closed


def test_readable_tar_does_not_mask_nonzero_zstd_exit(main_context):
    ctx = main_context
    ctx.process.wait.return_value = 1
    ctx.process.poll.return_value = 1
    with pytest.raises(ValueError, match="Archive decompression failed"):
        extract_image.main()
    assert (ctx.artifacts / "extracted/image.qcow2").read_bytes() == b"test"
    ctx.process.wait.assert_called_once_with()
    ctx.process.kill.assert_not_called()
    assert ctx.process.stdout.closed
    assert ctx.env.read_text(encoding="utf-8") == "EXISTING=value\n"


def test_extraction_failure_kills_and_reaps_running_child_without_publishing(main_context):
    ctx = main_context
    ctx.process.stdout.close()
    with stream([("../image.qcow2", tarfile.REGTYPE)]) as source:
        ctx.process.stdout = source
        ctx.process.poll.return_value = None
        with pytest.raises(ValueError, match="Unsafe or unexpected"):
            extract_image.main()
        assert ctx.process.method_calls == [("poll", (), {}), ("kill", (), {}), ("wait", (), {})]
        assert ctx.process.stdout.closed
        assert ctx.env.read_text(encoding="utf-8") == "EXISTING=value\n"


@pytest.mark.parametrize("count", [0, 2], ids=["no-archive", "multiple-archives"])
def test_archive_count_errors_do_not_start_decompressor_or_publish(main_context, count):
    ctx = main_context
    ctx.archive.unlink()
    for index in range(count):
        (ctx.artifacts / f"image-{index}.tar.zst").touch()
    with pytest.raises(ValueError, match=f"Expected exactly one archive, found {count}"):
        extract_image.main()
    ctx.popen.assert_not_called()
    assert not (ctx.artifacts / "extracted").exists()
    assert ctx.env.read_text(encoding="utf-8") == "EXISTING=value\n"
