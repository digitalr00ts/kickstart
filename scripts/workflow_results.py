"""Persist allowlisted workflow evidence without capturing command output or private state."""

import contextlib
import json
import os
import platform
import re
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import FrameType

MAX_POINTER_BYTES = 4096
RECOVERY = (
    "See docs/troubleshooting.md. Preserve source images and retained state. "
    "Confirm owned local/Lima workers have stopped before manual recovery; "
    "never delete live disks, keys, pointers or mounted build stages."
)


def architecture(value: str | None = None) -> str:
    """Normalize supported native CPU names."""
    value = value or platform.machine()
    arch = {"arm64": "aarch64", "amd64": "x86_64"}.get(value, value)
    if arch not in ("x86_64", "aarch64"):
        message = "Unsupported architecture"
        raise ValueError(message)
    return arch


def source_identity(root: Path) -> dict:
    """Record only validated Git identity and a dirty flag, never paths or remotes."""
    identity = {"commit": None, "dirty": None}
    try:
        commit = subprocess.run(
            ["git", "--no-pager", "rev-parse", "HEAD"],  # noqa: S607 -- Use the host Git on PATH.
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
        if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
            identity["commit"] = commit
        status = subprocess.run(
            ["git", "--no-pager", "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal"],  # noqa: S607 -- Host Git.
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        identity["dirty"] = bool(status.stdout)
    except OSError, subprocess.SubprocessError:
        pass
    return identity


def new_report(kind: str, source: dict) -> dict:
    """Initialize shared fields; absent runtime evidence is explicitly unknown."""
    return {
        "schema_version": 1,
        "workflow": kind,
        "source": source,
        "architecture": None,
        "fedora_release": None,
        "image": None,
        "result": "running",
        "phase": "preflight",
        "failure_phase": None,
        "exit_code": None,
        "child_exit_code": None,
        "interrupted_signal": None,
        "cleanup": "unknown",
        "logs": [],
        "retained_state": [],
        "recovery": RECOVERY,
    }


def run_directory(parent: Path, prefix: str) -> Path:
    """Reserve an owner-only run directory without reusing prior output."""
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=prefix, dir=parent))


def write_report(directory: Path, report: dict) -> None:
    """Atomically replace a private result file; never serialize environment or exceptions."""
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, prefix=".result-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(report, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(directory / "result.json")
    finally:
        temporary.unlink(missing_ok=True)


def command(argv: list[str], root: Path, env: dict[str, str], report: dict) -> int:
    """Retain the controlling terminal and forward one interrupt only to the child PID.

    Keep the inherited session, process group and standard streams so sudo can prompt.
    Never signal the shared process group: it includes the caller and possibly its shell.
    Terminal signals may already reach the child; forwarding cannot prove worker shutdown.
    Wait without timeout, forced kill, extra destruction or private-state deletion.
    """
    process = None
    received = None
    forwarded = False

    def forward(signum: int, _frame: FrameType | None) -> None:
        nonlocal received, forwarded
        if received is None:
            received = signum
        if process is not None and not forwarded:
            forwarded = True
            with contextlib.suppress(OSError):
                process.send_signal(received)

    previous = {sig: signal.signal(sig, forward) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        process = subprocess.Popen(  # noqa: S603 -- Caller supplies an argument list, never a shell string.
            argv,
            cwd=root,
            env=env,
            start_new_session=False,
        )
        if received is not None:
            forward(received, None)
        while True:
            try:
                status = process.wait()
                break
            except KeyboardInterrupt:
                forward(signal.SIGINT, None)
        report["child_exit_code"] = status
        report["interrupted_signal"] = received
        if received is not None:
            return 128 + received
        return status if status >= 0 else 128 - status
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def finish(directory: Path, report: dict, status: int) -> int:
    """Publish final evidence, retaining command failure status if publication also fails."""
    report["exit_code"] = status
    report["result"] = "aborted" if report["interrupted_signal"] else ("passed" if status == 0 else "failed")
    report["failure_phase"] = report["phase"] if status else None
    try:
        write_report(directory, report)
    except OSError:
        print("Unable to persist result.json (OSError); preserve all retained state.", file=sys.stderr)
        return status or 1
    print(f"Result: {directory / 'result.json'}")
    return status


def retained_pointer(env: dict[str, str]) -> list[dict[str, str]]:
    """Inspect only an explicit, owner-controlled Molecule pointer; never read runtime files."""
    ephemeral = env.get("MOLECULE_EPHEMERAL_DIRECTORY")
    if not ephemeral:
        return []
    pointer = Path(ephemeral).absolute() / "vm-state"
    try:
        info = pointer.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > MAX_POINTER_BYTES:
            return []
        entry = {"pointer": str(pointer)}
        state = Path(pointer.read_text().strip())
        info = state.lstat()
        if (
            state.parent == Path.home().resolve()
            and state.name.startswith(".molecule-vm-")
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077
        ):
            entry["directory"] = str(state)
    except OSError, ValueError:
        return []
    else:
        return [entry]
