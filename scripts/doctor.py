"""Check host prerequisites without installing tools, starting guests or modifying files."""

import argparse
import importlib.util
import operator
import os
import platform
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]


def load_helpers() -> ModuleType:
    """Load repository VM helpers without writing bytecode; restore the import flag on failure."""
    # Importing normally can create __pycache__, violating the read-only contract.
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location("doctor_vm_test", ROOT / "scripts/vm-test.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous


def read_toml(name: str) -> dict:
    """Read repository configuration without invoking dependency managers."""
    with (ROOT / name).open("rb") as stream:
        return tomllib.load(stream)


def python_compatible(pin: str, requirement: str) -> bool:
    """Compare numeric Python pins against explicit ordered version constraints.

    Reject unsupported specifiers rather than incorrectly claiming compatibility.
    """
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?", pin):
        return False
    version = tuple(map(int, pin.split(".")))
    version += (0,) * (3 - len(version))
    comparisons = {">=": operator.ge, "<=": operator.le, ">": operator.gt, "<": operator.lt, "==": operator.eq}
    for clause in requirement.split(","):
        match = re.fullmatch(r"\s*(>=|<=|==|>|<)\s*(\d+(?:\.\d+){0,2})\s*", clause)
        if not match:
            return False
        target = tuple(map(int, match[2].split(".")))
        target += (0,) * (3 - len(target))
        if not comparisons[match[1]](version, target):
            return False
    return True


def probe(binary: str, *args: str) -> subprocess.CompletedProcess:
    """Run a fixed read-only diagnostic with bounded runtime and no input."""
    return subprocess.run(  # noqa: S603 - PATH-resolved executable and fixed diagnostic arguments.
        [binary, *args],
        cwd=ROOT,
        timeout=5,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )


def check_hooks(git: str, check: Callable[[bool, str], None]) -> None:
    """Resolve Git's effective hook location, including worktrees and core.hooksPath."""
    try:
        result = probe(
            git,
            "--no-pager",
            "--no-optional-locks",
            "rev-parse",
            "--path-format=absolute",
            "--git-path",
            "hooks/pre-commit",
        )
        if result.returncode or not result.stdout.strip():
            check(False, "Cannot resolve pre-commit hook; run from a Git checkout/worktree")
            return
        hook = Path(result.stdout.strip())
        if not hook.is_absolute():
            hook = ROOT / hook
        installed = hook.is_file() and os.access(hook, os.X_OK)
        if installed:
            with hook.open() as stream:
                content = stream.read(65536)
            installed = any(marker in content for marker in ("prek", "pre_commit"))
        check(
            installed,
            f"Contributor pre-commit hook: {hook}; "
            "require an executable prek/pre-commit hook; use setup:dev to install",
        )
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        check(False, f"Cannot inspect Git hooks: {exc}")


def check_lock_metadata(config: dict, lock: dict, check: Callable[[bool, str], None]) -> None:
    """Check configured platform download metadata without contacting download URLs."""
    platforms = config["settings"]["lockfile_platforms"]
    for tool, declaration in config["tools"].items():
        version = declaration if isinstance(declaration, str) else declaration["version"]
        entries = [entry for entry in lock.get("tools", {}).get(tool, []) if entry.get("version") == version]
        allowed = declaration.get("os", []) if isinstance(declaration, dict) else []
        for target in platforms:
            os_name, arch = target.split("-", 1)
            if allowed and os_name not in allowed and f"{os_name}/{arch}" not in allowed:
                continue
            metadata = entries[0].get(f"platforms.{target}", {}) if entries else {}
            check(
                bool(metadata.get("url") and metadata.get("checksum")),
                f"Lock metadata {tool} {version} {target}: require URL and checksum (mirrors accepted)",
            )


def check_dev() -> int:
    """Report contributor prerequisites without importing VM helpers or changing state."""
    results = []

    def check(ok: bool, message: str) -> None:
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}: {message}")

    tools = (
        "mise",
        "git",
        "uv",
        "prek",
        "node",
        "ruff",
        "jactionlint",
        "tombi",
        "typos",
        "rumdl",
        "ryl",
        "shuck",
        "zizmor",
        "java",
        "jing",
    )
    binaries = {tool: shutil.which(tool) for tool in tools}
    for tool, binary in binaries.items():
        check(bool(binary), f"{tool}: {binary or 'Missing; configure contributor tools (Java/Jing for KIWI hooks)'}")
    try:
        pin = (ROOT / ".python-version").read_text().strip()
        requirement = read_toml("pyproject.toml")["project"]["requires-python"]
        compatible = python_compatible(pin, requirement)
        check(compatible, f"Python pin {pin} vs requires-python {requirement}; unsupported constraints fail closed")
        running = f"{sys.version_info.major}.{sys.version_info.minor}"
        check(running == ".".join(pin.split(".")[:2]), f"Running Python {running} vs pin {pin} (major/minor)")
    except (OSError, ValueError, KeyError) as exc:
        check(False, f"Cannot inspect Python configuration: {exc}")
    if binaries["git"]:
        check_hooks(binaries["git"], check)
    if binaries["java"]:
        try:
            result = probe(binaries["java"], "-version")
            check(result.returncode == 0, "Java runtime: java -version (PATH entries can be nonfunctional stubs)")
        except (OSError, subprocess.SubprocessError) as exc:
            check(False, f"Cannot query Java runtime: {exc}")
    try:
        check_lock_metadata(read_toml("mise.toml"), read_toml("mise.lock"), check)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        check(False, f"Cannot inspect lock metadata: {exc}")
    failures = results.count(False)
    print(f"Summary: {len(results) - failures} passed, {failures} failed (dev)")
    print(
        "Limitations: availability/configuration only, not tool-version, dependency-environment, hook execution or "
        "KIWI validation proof. URLs are not fetched; no installs, sync, guests or repairs are performed."
    )
    return int(bool(failures))


def main(argv: Sequence[str] | None = None) -> int:  # noqa: PLR0912, PLR0915 - Keep diagnostics in reporting order.
    """Report scoped prerequisites in sequence; return 1 if any check fails, otherwise 0.

    Args:
        argv: CLI arguments, or None to parse the process arguments.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("build", "test", "all", "dev"), default="all")
    args = parser.parse_args(argv)
    if args.scope == "dev":
        return check_dev()
    results = []

    def check(ok: bool | str | None, message: str) -> None:
        results.append(bool(ok))
        print(f"{'PASS' if ok else 'FAIL'}: {message}")

    system = platform.system()
    supported = system in ("Linux", "Darwin")
    check(supported, f"Host OS: {system}; use Linux or macOS (Darwin)")
    vm, arch = None, None
    if supported:
        try:
            vm = load_helpers()
            arch = vm.architecture()
            check(True, f"Native architecture: {arch}")
        except (OSError, ValueError, ImportError) as exc:
            check(False, f"Native architecture/helpers: {exc}; use x86_64 or aarch64")

    tools = {"uv": "Install uv; see docs/building.md#prerequisites"}
    if supported and args.scope in ("build", "all"):
        if system == "Linux":
            # Indicative essentials for the current Btrfs/EFI QCOW2 description, not systemdeps validation.
            for tool in (
                "dnf5",
                "rpm",
                "mount",
                "umount",
                "chroot",
                "losetup",
                "lsblk",
                "parted",
                "sgdisk",
                "mkfs.btrfs",
                "btrfs",
                "mkfs.vfat",
                "qemu-img",
            ):
                tools[tool] = "Install kiwi-systemdeps (Fedora) or equivalent host disk/filesystem tools"
            if os.geteuid() != 0:
                tools["sudo"] = "Install/configure sudo for privileged KIWI operations; no sudo probe is run"
        else:
            tools["limactl"] = "Install Lima: brew install lima"
            try:
                check(
                    ROOT.resolve().is_relative_to(Path.home().resolve()),
                    "Keep the checkout under home for Lima's writable home share",
                )
            except (OSError, RuntimeError) as exc:
                check(False, f"Cannot resolve checkout/home: {exc}; check path permissions/symlinks")

    testing = supported and args.scope in ("test", "all")
    if testing:
        for tool in ("qemu-img", "ssh", "ssh-keygen"):
            tools[tool] = "Install QEMU and OpenSSH clients; see docs/building.md#prerequisites"
        if arch:
            tools[f"qemu-system-{arch}"] = "Install native QEMU; see docs/building.md#prerequisites"
        tool = "virt-customize" if system == "Linux" else "limactl"
        tools[tool] = "Install libguestfs-tools-c (Linux) or Lima (macOS); see docs/testing.md"
        if system == "Darwin" and "IMAGE_PATH" in os.environ:
            try:
                image = Path(os.environ["IMAGE_PATH"])
                check(
                    image.is_absolute() and image.resolve().is_relative_to(Path.home().resolve()),
                    "IMAGE_PATH must be absolute and under home for Lima (existence not required)",
                )
            except (OSError, RuntimeError) as exc:
                check(False, f"Cannot resolve IMAGE_PATH/home: {exc}; check path permissions/symlinks")

    binaries = {}
    for tool, remedy in tools.items():
        binaries[tool] = shutil.which(tool)
        check(binaries[tool], f"{tool}: {binaries[tool] or remedy}")

    if testing:
        native = "kvm" if system == "Linux" else "hvf"
        accel = os.environ.get("QEMU_ACCEL", native)
        check(accel in (native, "tcg"), f"QEMU_ACCEL={accel!r}; choose {native} or explicit tcg")
        if accel == "kvm" and system == "Linux":
            check(
                os.access("/dev/kvm", os.R_OK | os.W_OK),
                "KVM read/write access: enable /dev/kvm access or set QEMU_ACCEL=tcg",
            )
        binary = binaries.get(f"qemu-system-{arch}")
        if binary:
            try:
                code, variables = vm.firmware(arch, binary)
                check(True, f"EFI pair lookup for {arch}: {code}, {variables}")
            except (OSError, ValueError, RuntimeError) as exc:
                check(
                    False,
                    f"EFI: {exc}; install matching firmware or set both "
                    "QEMU_EFI_CODE and QEMU_EFI_VARS (docs/testing.md)",
                )
            if system == "Darwin" and accel == "hvf":
                try:
                    result = subprocess.run(  # noqa: S603 - Trusted PATH-resolved QEMU; fixed read-only probe arguments.
                        [binary, "-accel", "help"],
                        check=True,
                        timeout=5,
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                    )
                    check(
                        "hvf" in result.stdout.split(),
                        "QEMU lists hvf (not proof it is usable); if absent install HVF-capable QEMU "
                        "or explicitly set QEMU_ACCEL=tcg",
                    )
                except (OSError, subprocess.SubprocessError) as exc:
                    check(
                        False,
                        f"Cannot query QEMU accelerators: {exc}; check QEMU installation "
                        "or explicitly set QEMU_ACCEL=tcg",
                    )
        else:
            check(False, "EFI lookup unavailable; install native QEMU and use a supported architecture")

    failures = results.count(False)
    print(f"Summary: {len(results) - failures} passed, {failures} failed ({args.scope})")
    print(
        "Limitations: indicative executable/path checks only; no proof KIWI systemdeps are complete, "
        "EFI files match in content, Lima guest readiness, or actual acceleration/boot. "
        "No built image is required or inspected. See docs/building.md and docs/testing.md."
    )
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
