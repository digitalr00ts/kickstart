"""Time the existing fast checks; cold/warm labels describe operator-observed first/warm runs only.

No caches are cleared. Child tasks retain their normal environment synchronization behavior.
Output is inherited to preserve failure details and pytest skip reports.
"""

import argparse
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

ROOT = Path(__file__).resolve().parents[1]
TASKS = ("check:python:fast", "check:artifacts", "check:workflows")


def main(argv: Sequence[str] | None = None) -> int:
    """Run tasks sequentially and optionally persist timings, preserving task failures.

    Args:
        argv: CLI arguments, or None for process arguments.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", default="unlabelled", help="Operator observation, e.g. cold (first run) or warm")
    parser.add_argument(
        "--json",
        nargs="?",
        const="",
        metavar="PATH",
        help="Opt in to JSON; omitted PATH selects output/benchmarks/<timestamp>.json",
    )
    args = parser.parse_args(argv)
    started = datetime.now(UTC)
    destination = None
    if args.json is not None:
        destination = (
            Path(args.json) if args.json else Path("output/benchmarks") / started.strftime("%Y%m%dT%H%M%S%fZ.json")
        )
        if not destination.is_absolute():
            destination = ROOT / destination
    print(f"Benchmark label: {args.label!r} (operator-provided observation, not verified cache state).", flush=True)
    print("Cold means an observed first run; warm means a repeat run. No caches are removed.", flush=True)
    total_start = time.perf_counter()
    results = []
    status = 0
    for task in TASKS:
        if status:
            results.append({"task": task, "status": "not_run", "seconds": None, "returncode": None})
            print(f"NOT RUN: {task} (earlier failure)", flush=True)
            continue
        print(f"RUN: {task}", flush=True)
        task_start = time.perf_counter()
        error = None
        try:
            result = subprocess.run(["mise", "run", task], cwd=ROOT, check=False)  # noqa: S603, S607 - Existing trusted project tasks.
            status = result.returncode if result.returncode >= 0 else 128 - result.returncode
        except OSError as exc:
            status = 127
            error = str(exc)
            print(f"FAIL: {task}: {exc}", file=sys.stderr, flush=True)
        except KeyboardInterrupt:
            status = 130
            error = "Interrupted by operator"
        elapsed = time.perf_counter() - task_start
        entry = {"task": task, "status": "failed" if status else "passed", "seconds": elapsed, "returncode": status}
        if error:
            entry["error"] = error
        results.append(entry)
        print(f"TIME: {task}: {elapsed:.3f}s (exit {status})", flush=True)
    total = time.perf_counter() - total_start
    print(f"TOTAL: {total:.3f}s (exit {status}); not a comprehensive CI or image/VM benchmark", flush=True)
    if destination is not None:
        report = {
            "schema_version": 1,
            "label": args.label,
            "label_source": "operator_observation",
            "started_at": started.isoformat(),
            "total_seconds": total,
            "returncode": status,
            "tasks": results,
            "limitations": "No cache-state verification or cache removal; child output is streamed, not parsed. "
            "Task success may include skipped tests; inspect child skip reports. Not comprehensive CI timing.",
        }
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(json.dumps(report, indent=2) + "\n")
            print(f"JSON: {destination}", flush=True)
        except OSError as exc:
            print(f"Cannot write benchmark JSON: {exc}", file=sys.stderr, flush=True)
            return status or 1
    return status


if __name__ == "__main__":
    sys.exit(main())
