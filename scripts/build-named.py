"""Build into a unique opt-in output root without changing the default build workflow."""

import argparse
import os
import re
import shlex
import sys
from pathlib import Path

import workflow_results as results

ROOT = Path(__file__).resolve().parents[1]


def validate(release: str, requested: str | None) -> str:
    """Reject unsupported release, platform and cross-build requests before invoking Bash."""
    native = results.architecture()
    arch = results.architecture(requested) if requested is not None else native
    if arch != native:
        message = "Cross-architecture builds are not supported"
        raise ValueError(message)
    system = results.platform.system()
    if system not in ("Linux", "Darwin") or (system == "Darwin" and native != "aarch64"):
        message = "Use native Linux x86_64/aarch64 or Apple Silicon macOS"
        raise ValueError(message)
    if not re.fullmatch(r"[0-9]+", release) or not (ROOT / "kiwi" / f"fedora-{release}.kiwi").is_file():
        message = "Select a numeric release with an existing KIWI description"
        raise ValueError(message)
    return arch


def successful_image(directory: Path, arch: str) -> Path:
    """Select exactly one published regular QCOW2, without following artifact symlinks."""
    images = list((directory / arch).glob("*.qcow2"))
    if len(images) != 1 or images[0].is_symlink() or not images[0].is_file():
        message = "Successful builder did not publish exactly one regular QCOW2"
        raise ValueError(message)
    return images[0].resolve(strict=True)


def main(argv: list[str] | None = None) -> int:
    """Run the unchanged builder, persist coarse evidence and print an unambiguous test handoff."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release", nargs="?", default="45")
    parser.add_argument("architecture", nargs="?")
    args = parser.parse_args(argv)
    source = results.source_identity(ROOT)
    report = results.new_report("build", source)
    label = args.release if re.fullmatch(r"[0-9]{1,3}", args.release) else "unknown"
    short = source["commit"][:12] if source["commit"] else "unknown"
    try:
        directory = results.run_directory(ROOT / "output/runs", f"fedora-{label}-{short}-")
    except OSError:
        print("Unable to reserve build report directory (OSError).", file=sys.stderr)
        return 1
    status = 1
    image = None
    try:
        arch = validate(args.release, args.architecture)
        report.update(architecture=arch, fedora_release=args.release)
        report["output_root"] = str(directory)
        env = dict(os.environ, OUTPUT_DIR=str(directory))
        report["phase"] = "build_command"
        results.write_report(directory, report)
        status = results.command(["bash", "scripts/build.sh", args.release, arch], ROOT, env, report)
        if status == 0:
            report["phase"] = "artifact_selection"
            image = successful_image(directory, arch)
            report["image"] = {"name": image.name, "path": str(image)}
            report["phase"] = "build_command"
    except KeyboardInterrupt:
        report["interrupted_signal"] = 2
        status = 130
    except (OSError, ValueError) as error:
        report["error"] = type(error).__name__
        status = status or 1
    status = results.finish(directory, report, status)
    if status == 0 and image is not None:
        print(f"IMAGE_PATH={shlex.quote(str(image))} mise run test")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
