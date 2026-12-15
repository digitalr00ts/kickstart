"""Exercise cleanup with temporary files and mocked host evidence only."""

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("clean", Path(__file__).resolve().parents[1] / "scripts/clean.py")
clean = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(clean)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    home = tmp_path / "home"
    home.mkdir()
    directory = root / "output/aarch64"
    directory.mkdir(parents=True)
    image = directory / "base.qcow2"
    image.write_bytes(b"published image")
    monkeypatch.setattr(clean, "ROOT", root)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(root)
    for variable in ("MOLECULE_EPHEMERAL_DIRECTORY", "MOLECULE_INSTANCE_CONFIG", "MOLECULE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(clean, "probe", lambda _argv: "init\npython\n")
    monkeypatch.setattr(clean, "mount_targets", lambda: [Path("/")])
    return root, home, image


def test_default_preview_and_explicit_apply(sandbox, capsys):
    root, _, image = sandbox
    manifest = image.with_suffix(".packages")
    manifest.write_text("keep")
    report = root / "output/compatibility/result.json"
    report.parent.mkdir()
    report.write_text("keep")
    log = root / "output/console.log"
    log.write_text("keep")
    assert clean.main([]) == 0
    assert clean.main(["--image", str(image)]) == 0
    assert "Would delete:" in capsys.readouterr().out
    assert image.exists()
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image), "--image", str(image)]) == 0
    assert not image.exists()
    assert all(path.read_text() == "keep" for path in (manifest, report, log))


def test_apply_requires_external_consumer_confirmation(sandbox):
    _, _, image = sandbox
    with pytest.raises(SystemExit, match="2"):
        clean.main(["--apply", "--image", str(image)])
    assert image.exists()


@pytest.mark.parametrize(
    "selection",
    [
        "output",
        "build/root.qcow2",
        "output/aarch64/../aarch64/base.qcow2",
        "output/aarch64/base.packages",
        "output/compatibility/overlay.qcow2",
        "output/aarch64/nested/base.qcow2",
        "/elsewhere/arbitrary.qcow2",
    ],
)
def test_reject_nonpublished_paths(sandbox, selection):
    assert clean.main(["--image", selection]) == 1
    assert sandbox[2].exists()


@pytest.mark.parametrize("name", [".molecule-vm-live", ".molecule-vm-orphan", ".molecule-compat-work"])
@pytest.mark.parametrize("kind", ["directory", "broken-link", "file"])
def test_any_home_state_blocks_without_pointer(sandbox, name, kind):
    _, home, image = sandbox
    state = home / name
    if kind == "directory":
        state.mkdir()
        (state / "customization-pending").touch()
    elif kind == "broken-link":
        state.symlink_to(home / "missing")
    else:
        state.touch()
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image)]) == 1
    assert image.exists()
    assert state.lstat()


@pytest.mark.parametrize("location", ["repo", "cache", "ansible", "ansible-hashed", "custom", "xdg"])
def test_dangling_molecule_state_blocks(sandbox, monkeypatch, location):
    root, home, image = sandbox
    locations = {
        "repo": root / ".molecule",
        "cache": home / ".cache/molecule",
        "ansible": home / ".ansible/tmp/molecule",
        "ansible-hashed": home / ".ansible/tmp/molecule.hash.compat",
        "custom": home / "custom/vm-state",
        "xdg": home / "xdg/molecule",
    }
    path = locations[location]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(home / "missing")
    if location == "custom":
        monkeypatch.setenv("MOLECULE_EPHEMERAL_DIRECTORY", str(path))
    elif location == "xdg":
        monkeypatch.setenv("XDG_CACHE_HOME", str(path.parent))
    assert clean.main(["--image", str(image)]) == 1
    assert image.exists()


@pytest.mark.parametrize(
    "name", ["qemu-system-aarch64", "virt-customize", "guestmount", "molecule", "ansible-playbook", "nbdkit"]
)
def test_visible_consumers_block_without_state(sandbox, monkeypatch, name):
    monkeypatch.setattr(clean, "probe", lambda _argv: f"/usr/bin/{name}\n")
    assert clean.main(["--image", str(sandbox[2])]) == 1


@pytest.mark.parametrize("failure", [PermissionError("denied"), subprocess.TimeoutExpired("ps", 10)])
def test_probe_failure_blocks(sandbox, monkeypatch, failure):
    def fail(_argv):
        raise failure

    monkeypatch.setattr(clean, "probe", fail)
    assert clean.main(["--apply", "--confirm-unused", "--image", str(sandbox[2])]) == 1
    assert sandbox[2].exists()


@pytest.mark.parametrize("kind", ["file-link", "parent-link", "hardlink", "directory"])
def test_unsafe_image_types(sandbox, kind):
    _, _, image = sandbox
    if kind == "parent-link":
        moved = image.parent.with_name("moved")
        image.parent.rename(moved)
        image.parent.symlink_to(moved, target_is_directory=True)
    elif kind == "hardlink":
        os.link(image, image.with_suffix(".alias"))
    else:
        image.unlink()
        if kind == "file-link":
            image.symlink_to(image.with_suffix(".missing"))
        else:
            image.mkdir()
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image)]) == 1
    assert image.lstat()


@pytest.mark.parametrize("target", ["output", "output/aarch64", "output/aarch64/base.qcow2", "output/other"])
def test_mounts_in_output_block(sandbox, monkeypatch, target):
    root, _, image = sandbox
    monkeypatch.setattr(clean, "mount_targets", lambda: [Path("/"), root / target])
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image)]) == 1
    assert image.exists()


def test_all_images_preflight_before_deletion(sandbox):
    _, _, image = sandbox
    assert (
        clean.main(
            ["--apply", "--confirm-unused", "--image", str(image), "--image", str(image.with_name("absent.qcow2"))]
        )
        == 1
    )
    assert image.exists()


def test_rechecks_state_before_unlink(sandbox, monkeypatch):
    _, home, image = sandbox
    original = clean.require_quiet

    def become_uncertain():
        original()
        (home / ".molecule-vm-racing").touch()

    monkeypatch.setattr(clean, "require_quiet", become_uncertain)
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image)]) == 1
    assert image.exists()


def test_changed_mounts_block_apply(sandbox, monkeypatch):
    _, _, image = sandbox
    results = iter([[Path("/")], [Path("/"), Path("/new-mount")]])
    monkeypatch.setattr(clean, "mount_targets", lambda: next(results))
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image)]) == 1
    assert image.exists()


@pytest.mark.parametrize("output", ["", "unrecognized mount output"])
@pytest.mark.usefixtures("sandbox")
def test_unavailable_mount_evidence_fails_closed(monkeypatch, output):
    monkeypatch.setattr(clean, "mount_targets", ORIGINAL_MOUNT_TARGETS)
    monkeypatch.setattr(clean.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(clean, "probe", lambda _argv: output)
    with pytest.raises(ValueError, match="Cannot"):
        clean.mount_targets()


ORIGINAL_MOUNT_TARGETS = clean.mount_targets


@pytest.mark.usefixtures("sandbox")
def test_parse_macos_mounts(monkeypatch):
    monkeypatch.setattr(clean.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(clean, "probe", lambda _argv: "/dev/disk1 on / (apfs, local)\nmap on /some space (autofs)\n")
    assert ORIGINAL_MOUNT_TARGETS() == [Path("/"), Path("/some space")]


@pytest.mark.usefixtures("sandbox")
@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        ("1 0 8:1 / / rw - ext4 /dev/root rw\n", [Path("/")]),
        (
            "1 0 8:1 / / rw - ext4 /dev/root rw\n2 1 8:2 / /some\\040space rw - ext4 /dev/other rw\n",
            [Path("/"), Path("/some space")],
        ),
    ],
)
def test_parse_linux_mounts(monkeypatch, evidence, expected):
    monkeypatch.setattr(clean.platform, "system", lambda: "Linux")
    monkeypatch.setattr(Path, "read_text", lambda _self: evidence)
    assert ORIGINAL_MOUNT_TARGETS() == expected


@pytest.mark.usefixtures("sandbox")
@pytest.mark.parametrize("evidence", ["", "malformed", "1 0 8:1 / relative rw - ext4 /dev/root rw\n"])
def test_linux_mount_uncertainty_blocks(monkeypatch, evidence):
    monkeypatch.setattr(clean.platform, "system", lambda: "Linux")
    monkeypatch.setattr(Path, "read_text", lambda _self: evidence)
    with pytest.raises(ValueError, match="Cannot"):
        ORIGINAL_MOUNT_TARGETS()


def test_unlink_failure_reports_failure_without_success(sandbox, monkeypatch, capsys):
    _, _, image = sandbox

    def denied(*_args, **_kwargs):
        message = "denied"
        raise PermissionError(message)

    monkeypatch.setattr(clean.os, "unlink", denied)
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image)]) == 1
    assert image.exists()
    output = capsys.readouterr()
    assert "Deleted:" not in output.out
    assert "denied" in output.err


@pytest.mark.parametrize("arch", ["aarch64", "x86_64"])
@pytest.mark.parametrize("run", [None, "fedora-45-abc123def456-a1b2_c3d", "fedora-44-unknown-123abcde"])
@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_published_layout_path_acceptance(sandbox, arch, run, absolute):
    root, _, _ = sandbox
    directory = root / "output"
    if run is not None:
        directory = directory / "runs" / run
    image = directory / arch / "selected.qcow2"
    selection = str(image if absolute else image.relative_to(root))
    assert clean.selected_path(selection) == image


@pytest.mark.parametrize(
    ("arch", "run", "absolute"),
    [("x86_64", None, False), ("aarch64", "fedora-45-abc123def456-a1b2_c3d", True)],
    ids=["default-relative", "named-absolute"],
)
def test_published_layouts_preview_and_apply_preserve_other_files(sandbox, arch, run, absolute):
    root, _, original = sandbox
    directory = root / "output"
    if run is not None:
        directory = directory / "runs" / run
    directory = directory / arch
    directory.mkdir(parents=True, exist_ok=True)
    image = directory / "selected.qcow2"
    image.write_bytes(b"selected image")
    manifest = image.with_suffix(".packages")
    manifest.write_text("preserve manifest")
    report = directory.parent / "result.json"
    report.write_text("preserve report")
    log = directory / "build.log"
    log.write_text("preserve log")
    selection = str(image if absolute else image.relative_to(root))
    assert clean.selected_path(selection) == image
    assert clean.main(["--image", selection]) == 0
    assert image.exists()
    assert clean.main(["--apply", "--confirm-unused", "--image", selection]) == 0
    assert not image.exists()
    assert original.exists()
    assert manifest.read_text() == "preserve manifest"
    assert report.read_text() == "preserve report"
    assert log.read_text() == "preserve log"
    assert directory.is_dir()


@pytest.mark.parametrize(
    "selection",
    [
        "output/runs/fedora-45-abc123-random/aarch64/../aarch64/base.qcow2",
        "output/runs/fedora-45-abc123-random/aarch64/nested/base.qcow2",
        "output/runs/fedora-45-abc123-random/aarch64/base.packages",
        "output/runs/fedora-45-abc123-random/result.qcow2",
        "output/runs/fedora-45-abc123-random/arm64/base.qcow2",
        "output/runs/arbitrary/aarch64/base.qcow2",
        "output/runs/fedora-rawhide-abc123-random/aarch64/base.qcow2",
        "output/runs/fedora-45-nothex-random/aarch64/base.qcow2",
        "output/runs/fedora-45-unknown-/aarch64/base.qcow2",
        "output/runs/fedora-45-unknown-random-extra/aarch64/base.qcow2",
        "output/other/fedora-45-abc123-random/aarch64/base.qcow2",
    ],
)
def test_reject_malformed_named_run_paths(sandbox, selection):
    with pytest.raises(ValueError, match=r"traversal|Select only"):
        clean.selected_path(selection)
    assert sandbox[2].exists()


def test_named_run_symlink_parent_blocks(sandbox):
    root, _, image = sandbox
    runs = root / "output/runs"
    runs.mkdir()
    (runs / "fedora-45-abc123-random").symlink_to(root / "output", target_is_directory=True)
    selection = runs / "fedora-45-abc123-random/aarch64" / image.name
    assert clean.main(["--apply", "--confirm-unused", "--image", str(selection)]) == 1
    assert image.exists()


@pytest.mark.parametrize("location", [".cache/molecule", ".ansible/tmp/molecule.hash.qemu"])
def test_empty_molecule_cache_is_allowed_but_preserved(sandbox, location):
    _, home, image = sandbox
    cache = home / location
    cache.mkdir(parents=True)
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image)]) == 0
    assert not image.exists()
    assert cache.is_dir()


@pytest.mark.parametrize("nested", [False, True], ids=["direct", "nested"])
def test_nonempty_molecule_cache_remains_uncertain(sandbox, nested):
    _, home, image = sandbox
    cache = home / ".cache/molecule"
    if nested:
        cache = cache / "checkout/qemu"
    cache.mkdir(parents=True)
    state = cache / "console.log"
    state.write_text("preserve")
    assert clean.main(["--apply", "--confirm-unused", "--image", str(image)]) == 1
    assert image.exists()
    assert state.read_text() == "preserve"
