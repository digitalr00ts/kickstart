"""Run explicitly requested collection compatibility against a disposable native guest."""

import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from types import FrameType

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "5592311a54ea7c7782db8a258f1e53b3edeae73c"
VERSIONS = {"drts.casc": "1.0.0", "ansible.posix": "2.2.2", "ansible.utils": "6.1.1"}
REQUIREMENTS = {
    "collections": [
        {"name": "https://github.com/drts01/ansible-collection.git", "type": "git", "version": COMMIT},
        {"name": "ansible.posix", "version": VERSIONS["ansible.posix"]},
        {"name": "ansible.utils", "version": VERSIONS["ansible.utils"]},
    ]
}
SPEC = importlib.util.spec_from_file_location("compat_vm_test", ROOT / "scripts/vm-test.py")
vm = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vm)
INSTALL_TIMEOUT = 900
TEST_TIMEOUT = 3600
DESTROY_TIMEOUT = 600
TERMINATE_TIMEOUT = 10


class TerminationUnconfirmed(subprocess.SubprocessError):
    """A command was interrupted; detached workers may still be accessing private state."""


def command(argv: list[str], env: dict[str, str], timeout: int) -> str:
    """Bound commands without claiming that detached Ansible or SSH workers stopped."""
    with subprocess.Popen(  # noqa: S603 -- Internal argument lists, no shell; explicitly invoked host tools.
        argv,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE if "--format=json" in argv else None,
        text=True,
        start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(timeout=timeout)
        except BaseException as error:
            # Detached Ansible/SSH sessions are outside this process group, even if its leader exits.
            with contextlib.suppress(OSError, KeyboardInterrupt):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=TERMINATE_TIMEOUT)
                except subprocess.TimeoutExpired, KeyboardInterrupt:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
            message = "Command termination unconfirmed; detached workers may remain"
            raise TerminationUnconfirmed(message) from error
        if process.returncode < 0:
            message = "Command exited on a signal; detached workers may remain"
            raise TerminationUnconfirmed(message)
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, argv)
        return output or ""


def digest(image: Path) -> str:
    """Hash the complete source artifact without loading it into memory."""
    with image.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def install(work: Path, env: dict[str, str]) -> dict[str, str]:
    """Install only explicit requirements and validate isolated resolved manifests."""
    requirements = ROOT / "molecule/compat/requirements.yml"
    if yaml.safe_load(requirements.read_text()) != REQUIREMENTS:
        message = "Compatibility requirements differ from the immutable pins"
        raise ValueError(message)
    collections = work / "collections"
    command(
        ["ansible-galaxy", "collection", "install", "--no-deps", "-r", str(requirements), "-p", str(collections)],
        env,
        INSTALL_TIMEOUT,
    )
    listing = json.loads(
        command(
            ["ansible-galaxy", "collection", "list", "-p", str(collections), "--format=json"],
            env,
            INSTALL_TIMEOUT,
        )
    )
    private = (collections / "ansible_collections").resolve()
    resolved = {
        name: info["version"]
        for location, entries in listing.items()
        if Path(location).resolve() == private
        for name, info in entries.items()
    }
    if resolved != VERSIONS:
        message = "Resolved private collections differ from the pinned versions"
        raise ValueError(message)
    for name, version in VERSIONS.items():
        namespace, collection = name.split(".")
        manifest = json.loads((private / namespace / collection / "MANIFEST.json").read_text())["collection_info"]
        if (manifest["namespace"], manifest["name"], manifest["version"]) != (namespace, collection, version):
            message = "Installed collection manifest differs from the pinned identity"
            raise ValueError(message)
    return resolved


def marker(path: Path, field: str, arch: str) -> str:
    """Accept only successful, architecture-matched Fedora evidence; return the release."""
    data = json.loads(path.read_text())
    release = str(data.get("fedora_release", ""))
    if data.get(field) != "passed" or data.get("architecture") != arch or not re.fullmatch(r"[0-9]{2,3}", release):
        message = "Missing or invalid guest verification evidence"
        raise ValueError(message)
    return release


def execute(work: Path, report_dir: Path, arch: str, image: Path, report: dict) -> None:
    """Run the scenario and retain private state unless teardown is confirmed."""
    env = dict(os.environ)
    env.update(
        {
            "COMPAT_COLLECTIONS_PATH": str(work / "collections"),
            "ANSIBLE_COLLECTIONS_PATH": str(work / "collections"),
            "ANSIBLE_COLLECTIONS_SCAN_SYS_PATH": "false",
            "ANSIBLE_STDOUT_CALLBACK": "ansible.builtin.default",
            "MOLECULE_EPHEMERAL_DIRECTORY": str(work / "molecule"),
            "COMPAT_BASE_REPORT": str(work / "base.json"),
            "COMPAT_GUEST_REPORT": str(work / "guest.json"),
            "COMPAT_AIDE_BASELINE": str(work / "aide.sha256"),
            "IMAGE_PATH": str(image),
            "VM_LOG_DIR": str(report_dir / "logs"),
        }
    )
    attempted = False
    termination_unconfirmed = False
    try:
        report["collections"] = install(work, env)
        attempted = True
        report["test"] = "failed"
        command(["molecule", "test", "-s", "compat"], env, TEST_TIMEOUT)
        report["test"] = "passed"
    except TerminationUnconfirmed, subprocess.TimeoutExpired, KeyboardInterrupt:
        termination_unconfirmed = True
        raise
    finally:
        if attempted and not termination_unconfirmed:
            try:
                command(["molecule", "destroy", "-s", "compat"], env, DESTROY_TIMEOUT)
                report["cleanup"] = "passed"
            except (OSError, subprocess.SubprocessError, KeyboardInterrupt) as error:
                termination_unconfirmed = isinstance(
                    error, (TerminationUnconfirmed, subprocess.TimeoutExpired, KeyboardInterrupt)
                )
                report["cleanup"] = "failed"
        else:
            report["cleanup"] = "passed"
        if (
            termination_unconfirmed
            or (work / "molecule/vm-state").exists()
            or (work / "molecule/vm-state").is_symlink()
        ):
            report["cleanup"] = "failed"
        for filename, field, result in (
            ("base.json", "base_validation", "base_validation"),
            ("guest.json", "verification", "compatibility"),
        ):
            try:
                release = marker(work / filename, field, arch)
                if result == "compatibility" and (
                    report["base_validation"] != "passed"
                    or release != report.get("fedora_release")
                    or report["test"] != "passed"
                ):
                    continue
                report["fedora_release"] = release
                report[result] = "passed"
            except OSError, ValueError, TypeError, AttributeError:
                pass
        if report["cleanup"] == "passed":
            try:
                shutil.rmtree(work)
            except OSError:
                report["cleanup"] = "failed"
        if termination_unconfirmed:
            print(
                "RECOVERY REQUIRED: workers may remain. Do not run destroy or delete private state "
                f"until worker shutdown is confirmed; retain all work and the Molecule pointer: {work}"
            )
        elif report["cleanup"] != "passed":
            print(f"Cleanup unconfirmed; retain private work and Molecule pointer: {work}")


def main() -> int:
    """Publish a credential-free result even when installation or the scenario fails."""
    os.umask(0o077)
    arch = vm.architecture()
    parent = Path(os.environ.get("COMPAT_REPORT_DIR", str(ROOT / "output/compatibility"))).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    report_dir = Path(tempfile.mkdtemp(prefix=f"{arch}-", dir=parent))
    report = {
        "architecture": arch,
        "fedora_release": None,
        "requirement_commit": COMMIT,
        "collections": {},
        "base_validation": "failed",
        "compatibility": "failed",
        "test": "not_run",
        "cleanup": "not_run",
        "source_unchanged": "failed",
        "result": "failed",
    }
    image = None
    try:
        image = vm.image_path(arch)
        report["image"] = {"name": image.name, "path": str(image), "sha256_before": digest(image), "sha256_after": None}
        work = Path(tempfile.mkdtemp(prefix=".molecule-compat-", dir=Path.home().resolve()))
        execute(work, report_dir, arch, image, report)
    except KeyboardInterrupt:
        report["result"] = "aborted"
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ) as error:
        # Exception messages and subprocess output can contain credentials; record only their class.
        report["error"] = type(error).__name__
    finally:
        if image is not None and "image" in report:
            try:
                after = digest(image)
                report["image"]["sha256_after"] = after
                report["source_unchanged"] = "passed" if after == report["image"]["sha256_before"] else "failed"
            except OSError:
                report["source_unchanged"] = "failed"
        if (
            all(
                report[field] == "passed"
                for field in (
                    "base_validation",
                    "compatibility",
                    "test",
                    "cleanup",
                    "source_unchanged",
                )
            )
            and report["result"] != "aborted"
        ):
            report["result"] = "passed"
        destination = report_dir / "result.json"
        destination.write_text(json.dumps(report, indent=2) + "\n")
        print(f"Compatibility result: {destination}")
    return 0 if report["result"] == "passed" else 1


def interrupted(_signum: int, _frame: FrameType | None) -> None:
    """Convert termination into the same teardown path as an interrupted test."""
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    raise SystemExit(main())
