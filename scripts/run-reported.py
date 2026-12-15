"""Report the unchanged base Molecule command without adding lifecycle operations."""

import argparse
import contextlib
import os
import sys
from pathlib import Path

import workflow_results as results

ROOT = Path(__file__).resolve().parents[1]


def source_image(env: dict[str, str], arch: str | None) -> dict[str, str] | None:
    """Record a source path when unambiguous, leaving actual image validation to Molecule."""
    explicit = env.get("IMAGE_PATH")
    if explicit:
        image = Path(explicit)
        if not image.is_absolute():
            return None
    elif arch:
        images = list((ROOT / "output" / arch).glob("*.qcow2"))
        if len(images) != 1:
            return None
        image = images[0]
    else:
        return None
    if not image.is_file():
        return None
    return {"name": image.name, "path": str(image.resolve())}


def main(argv: list[str] | None = None) -> int:
    """Preserve Molecule's status and teardown; store only allowlisted metadata and log paths."""
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    report = results.new_report("base_test", results.source_identity(ROOT))
    try:
        directory = results.run_directory(ROOT / "output/reports", "qemu-")
    except OSError:
        print("Unable to reserve test report directory (OSError).", file=sys.stderr)
        return 1
    env = dict(os.environ, VM_LOG_DIR=str(directory / "logs"))
    status = 1
    try:
        with contextlib.suppress(ValueError):
            report["architecture"] = results.architecture()
        report["image"] = source_image(env, report["architecture"])
        report["phase"] = "molecule_test_command"
        results.write_report(directory, report)
        status = results.command(["molecule", "test", "-s", "qemu"], ROOT, env, report)
    except KeyboardInterrupt:
        report["interrupted_signal"] = 2
        status = 130
    except OSError as error:
        report["error"] = type(error).__name__
    report["retained_state"] = results.retained_pointer(env)
    report["logs"] = [
        str(path)
        for name in ("console.log", "supervisor.log")
        if (path := directory / "logs" / name).is_file() and not path.is_symlink()
    ]
    return results.finish(directory, report, status)


if __name__ == "__main__":
    raise SystemExit(main())
