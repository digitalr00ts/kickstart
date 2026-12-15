"""Preview or explicitly unlink selected published images; never recover VM/build state.

Select --image output/<arch>/<name>.qcow2 or
--image output/runs/fedora-<release>-<commit-or-unknown>-<random>/<arch>/<name>.qcow2
(repeatable). Add --apply and --confirm-unused only after stopping all builds,
tests and external/remote image consumers. Checks are conservative snapshots, not
synchronization with producers or proof that arbitrary external QEMU overlays do
not reference an image. Empty Molecule cache directories are allowed; nonempty
caches remain uncertain, even if they contain only old logs or lock files.
Private ~/.molecule-vm-* and ~/.molecule-compat-* entries always block cleanup.
"""

import argparse
import contextlib
import os
import platform
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

ROOT = Path(__file__).resolve().parents[1]
MIN_MOUNT_FIELDS = 10
IMAGE_PATH_PARTS = 2
NAMED_IMAGE_PATH_PARTS = 4
NAMED_RUN = re.compile(r"fedora-[0-9]+-(?:[0-9a-f]+|unknown)-[a-z0-9_]+")


def refuse(message: str) -> None:
    """Raise an actionable refusal without changing resources."""
    raise ValueError(message)


def probe(argv: list[str]) -> str:
    """Require a successful, bounded read-only host probe."""
    return subprocess.run(  # noqa: S603 -- Fixed read-only commands, never shell input.
        argv, check=True, capture_output=True, text=True, timeout=10
    ).stdout


def require_quiet() -> None:
    """Reject retained state and visible disk workers, including uncertain state."""
    home = Path.home()
    for entry in home.iterdir():
        if entry.name.startswith((".molecule-vm-", ".molecule-compat-")):
            refuse(f"Retain VM/customization/compatibility state and recover manually: {entry}")
    candidates = [ROOT / ".molecule", home / ".cache/molecule", home / ".ansible/tmp/molecule"]
    candidates.extend(
        Path(os.environ[variable])
        for variable in ("MOLECULE_EPHEMERAL_DIRECTORY", "MOLECULE_INSTANCE_CONFIG", "MOLECULE_HOME")
        if os.environ.get(variable)
    )
    # Molecule versions also use molecule.<hash>.<scenario> below Ansible's tmp parent.
    for directory in (home / ".ansible/tmp", home / ".cache"):
        try:
            entries = list(directory.iterdir())
        except FileNotFoundError:
            continue
        candidates.extend(entry for entry in entries if entry.name.startswith("molecule"))
    if os.environ.get("XDG_CACHE_HOME"):
        candidates.append(Path(os.environ["XDG_CACHE_HOME"]) / "molecule")
    for path in candidates:
        # lstat preserves broken pointers and propagates permission errors.
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(info.st_mode) and not any(path.iterdir()):
            continue
        refuse(f"Molecule state is uncertain; preserve and inspect before cleanup: {path}")
    processes = probe(["ps", "-axo", "comm="])
    if not processes.strip():
        refuse("Cannot establish process visibility")
    for line in processes.splitlines():
        name = Path(line.strip()).name.lower()
        if name.startswith(("qemu", "virt-", "guest", "libguestfs", "molecule", "ansible", "nbdkit")):
            refuse(f"Possible active image consumer: {name}; stop and verify consumers manually")


def mount_targets() -> list[Path]:
    """Read mount targets, rejecting unavailable or unrecognized host evidence."""
    system = platform.system()
    targets = []
    if system == "Linux":
        for line in Path("/proc/self/mountinfo").read_text().splitlines():
            fields = line.split()
            if len(fields) < MIN_MOUNT_FIELDS or " - " not in line:
                refuse("Cannot parse mountinfo")
            targets.append(fields[4])
    elif system == "Darwin":
        for line in probe(["/sbin/mount"]).splitlines():
            match = re.fullmatch(r".+ on (/.*) \(.+\)", line)
            if not match:
                refuse("Cannot parse mount output")
            targets.append(match[1])
    else:
        refuse("Only Linux and macOS mount checks are supported")
    if "/" not in targets or any(not target.startswith("/") for target in targets):
        refuse("Cannot establish mount visibility")
    return [Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), target)) for target in targets]


def selected_path(raw: str) -> Path:
    """Allow only default or named-run architecture output files without traversal."""
    path = Path(raw)
    if ".." in path.parts:
        refuse("Parent traversal is forbidden")
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        parts = path.relative_to(ROOT / "output").parts
    except ValueError:
        refuse("Select a published image under this checkout's output directory")
        raise  # pragma: no cover -- refuse always raises.
    default = len(parts) == IMAGE_PATH_PARTS
    named = len(parts) == NAMED_IMAGE_PATH_PARTS and parts[0] == "runs" and NAMED_RUN.fullmatch(parts[1]) is not None
    if not (default or named) or parts[-2] not in ("aarch64", "x86_64") or path.suffix != ".qcow2":
        refuse(
            "Select only output/<arch>/<name>.qcow2 or "
            "output/runs/fedora-<release>-<commit-or-unknown>-<random>/<arch>/<name>.qcow2"
        )
    return path


@contextlib.contextmanager
def image_parent(path: Path):  # noqa: ANN201 -- Generator context manager yields a directory descriptor.
    """Pin the parent directory without following any symlink component."""
    descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parent.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def image_identity(parent: int, name: str) -> os.stat_result:
    """Require an owned single-link regular file, not an overlay state pointer."""
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        refuse(f"Refusing symlink, special, hardlinked or foreign-owned image: {name}")
    return info


def clean(images: list[Path], *, apply: bool) -> None:
    """Preflight every selection before unlinking only the selected names."""
    require_quiet()
    targets = mount_targets()
    output = ROOT / "output"
    if any(target == output or output in target.parents for target in targets):
        refuse("A mount exists in output; preserve it and inspect manually")
    with contextlib.ExitStack() as stack:
        pinned = []
        for path in images:
            parent = stack.enter_context(image_parent(path))
            pinned.append((path, parent, image_identity(parent, path.name)))
        for path, parent, original in pinned:
            if apply:
                require_quiet()
                if mount_targets() != targets or image_identity(parent, path.name) != original:
                    refuse("Image or mounts changed during cleanup; stop concurrent operations")
                os.unlink(path.name, dir_fd=parent)
            print(f"{'Deleted' if apply else 'Would delete'}: {path}")


def main(argv: Sequence[str] | None = None) -> int:
    """Return failure on uncertainty; default to a non-mutating preview."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--image", action="append", default=[], help="Exact published QCOW2 path; repeat to select more"
    )
    parser.add_argument("--apply", action="store_true", help="Delete only explicitly selected image files")
    parser.add_argument(
        "--confirm-unused",
        action="store_true",
        help="Confirm all builds/tests and external/remote image consumers are stopped; prevent concurrent starts",
    )
    args = parser.parse_args(argv)
    if args.apply and not args.confirm_unused:
        parser.error("--apply requires --confirm-unused; state absence does not prove external consumers are safe")
    try:
        images = list(dict.fromkeys(selected_path(raw) for raw in args.image))
        if images:
            clean(images, apply=args.apply)
        else:
            print("No images selected; nothing to delete. Use --image PATH (repeatable).")
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"Cleanup refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
