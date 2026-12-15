"""Exercise compatibility orchestration without network access or real guests."""

import hashlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from molecule.config import Config

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("compat_runner", ROOT / "scripts/test-compat.py")
compat = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compat)
RUN_COMMAND = compat.command


@pytest.fixture
def scenario(tmp_path):
    scenario = SimpleNamespace()
    scenario.root = tmp_path
    scenario.image = scenario.root / "selected.qcow2"
    scenario.image.write_bytes(b"source image")
    scenario.work = scenario.root / "private"
    scenario.work.mkdir(mode=0o700)
    scenario.reports = scenario.root / "reports"
    scenario.commands = []
    scenario.environments = []
    scenario.base = True
    scenario.guest = True
    scenario.releases = {"base.json": "45", "guest.json": "45"}
    scenario.test_error = None
    scenario.destroy_error = None
    scenario.install_error = None
    scenario.pointer_remains = False
    scenario.modify = False
    scenario.listed_versions = dict(compat.VERSIONS)
    scenario.manifest_version = "1.0.0"
    scenario.stdout = io.StringIO()
    with ExitStack() as stack:
        for target, value in (
            (
                patch.dict(
                    os.environ,
                    {"COMPAT_REPORT_DIR": str(scenario.reports), "SECRET_TOKEN": "credential-canary"},
                    clear=True,
                ),
                None,
            ),
            (patch.object(compat.vm, "architecture", return_value="aarch64"), None),
            (patch.object(compat.vm, "image_path", return_value=scenario.image), "select"),
            (patch.object(compat, "command", side_effect=lambda *args: command(scenario, *args)), None),
        ):
            mocked = stack.enter_context(target)
            if value:
                setattr(scenario, value, mocked)
        original = compat.tempfile.mkdtemp

        def directory(*args, **kwargs):
            if kwargs.get("prefix") == ".molecule-compat-":
                assert kwargs["dir"] == Path.home().resolve()
                return str(scenario.work)
            return original(*args, **kwargs)

        target = patch.object(compat.tempfile, "mkdtemp", side_effect=directory)
        stack.enter_context(target)

        yield scenario


def command(scenario, argv, env, timeout):
    scenario.commands.append((argv, timeout))
    scenario.environments.append(env)
    if "install" in argv:
        if scenario.install_error:
            raise scenario.install_error
        for name, version in compat.VERSIONS.items():
            namespace, collection = name.split(".")
            path = scenario.work / "collections/ansible_collections" / namespace / collection
            path.mkdir(parents=True)
            (path / "MANIFEST.json").write_text(
                json.dumps(
                    {
                        "collection_info": {
                            "namespace": namespace,
                            "name": collection,
                            "version": scenario.manifest_version if name == "drts.casc" else version,
                        }
                    }
                )
            )
    if "list" in argv:
        return json.dumps(
            {
                str(scenario.work / "collections/ansible_collections"): {
                    name: {"version": version} for name, version in scenario.listed_versions.items()
                },
                "/ambient/ansible_collections": {"untrusted.collection": {"version": "99"}},
            }
        )
    if "test" in argv:
        (scenario.work / "molecule").mkdir()
        (scenario.work / "molecule/vm-state").write_text("/private/state/ssh-key-and-overlay")
        if scenario.base:
            write_marker(scenario, "base.json", "base_validation")
        if scenario.guest:
            write_marker(scenario, "guest.json", "verification")
        if scenario.modify:
            scenario.image.write_bytes(b"modified source")
        if scenario.test_error:
            raise scenario.test_error
    if "destroy" in argv:
        if not scenario.pointer_remains:
            (scenario.work / "molecule/vm-state").unlink(missing_ok=True)
        if scenario.destroy_error:
            raise scenario.destroy_error
    return ""


def write_marker(scenario, name, field):
    (scenario.work / name).write_text(
        json.dumps(
            {
                field: "passed",
                "fedora_release": scenario.releases[name],
                "architecture": "aarch64",
                "private_key": "credential-canary",
            }
        )
    )


def run_report(scenario):
    with redirect_stdout(scenario.stdout):
        code = compat.main()
    paths = list(scenario.reports.glob("aarch64-*/result.json"))
    assert len(paths) == 1
    assert scenario.work not in paths[0].parents
    return code, json.loads(paths[0].read_text())


def test_pins_are_exact_and_install_disables_dependency_resolution(scenario):
    requirements = yaml.safe_load((ROOT / "molecule/compat/requirements.yml").read_text())
    assert requirements == compat.REQUIREMENTS
    assert requirements["collections"][0]["version"] == "5592311a54ea7c7782db8a258f1e53b3edeae73c"
    code, report = run_report(scenario)
    assert code == 0
    assert report["collections"] == {"drts.casc": "1.0.0", "ansible.posix": "2.2.2", "ansible.utils": "6.1.1"}
    assert "--no-deps" in scenario.commands[0][0]
    assert scenario.commands[0][0][-2:] == ["-p", str(scenario.work / "collections")]
    assert not scenario.work.exists()


def test_source_selection_delegates_to_helper_and_env_is_isolated(scenario):
    code, report = run_report(scenario)
    assert code == 0
    scenario.select.assert_called_once_with("aarch64")
    assert report["image"]["path"] == str(scenario.image)
    expected = hashlib.sha256(b"source image").hexdigest()
    assert report["image"]["sha256_before"] == expected
    assert report["image"]["sha256_after"] == expected
    for env in scenario.environments:
        assert env["IMAGE_PATH"] == str(scenario.image)
        assert env["ANSIBLE_COLLECTIONS_SCAN_SYS_PATH"] == "false"
        assert env["ANSIBLE_COLLECTIONS_PATH"] == str(scenario.work / "collections")
        assert env["COMPAT_COLLECTIONS_PATH"] == env["ANSIBLE_COLLECTIONS_PATH"]
        assert env["MOLECULE_EPHEMERAL_DIRECTORY"] == str(scenario.work / "molecule")
        assert env["COMPAT_BASE_REPORT"] == str(scenario.work / "base.json")
        assert env["COMPAT_GUEST_REPORT"] == str(scenario.work / "guest.json")
        assert env["COMPAT_AIDE_BASELINE"] == str(scenario.work / "aide.sha256")
        assert Path(env["VM_LOG_DIR"]).is_relative_to(scenario.reports)
        assert Path(env["VM_LOG_DIR"]).name == "logs"
    assert compat.TEST_TIMEOUT >= 1200


def test_inherited_json_callback_cannot_bypass_molecule_idempotence(scenario):
    with patch.dict(os.environ, {"ANSIBLE_STDOUT_CALLBACK": "ansible.posix.json"}):
        code, _ = run_report(scenario)
    assert code == 0
    for env in scenario.environments:
        assert env["ANSIBLE_STDOUT_CALLBACK"] == "ansible.builtin.default"
    # Exercise Molecule's actual environment merging, not only the wrapper's dictionary.
    with (
        patch.dict(os.environ, scenario.environments[-1], clear=True),
        patch("molecule.config.get_app"),
    ):
        config = Config(str(ROOT / "molecule/compat/molecule.yml"))
        assert config.provisioner.env["ANSIBLE_STDOUT_CALLBACK"] == "ansible.builtin.default"


def test_rejected_source_does_not_install_or_launch(scenario):
    scenario.select.side_effect = ValueError("ambiguous or non-standalone image")
    code, report = run_report(scenario)
    assert code == 1
    assert report["test"] == "not_run"
    assert scenario.commands == []
    assert "image" not in report


def test_dependency_failure_does_not_launch_molecule_and_still_hashes(scenario):
    scenario.install_error = subprocess.CalledProcessError(1, ["install"], output="credential-canary")
    code, report = run_report(scenario)
    assert code == 1
    assert report["test"] == "not_run"
    assert report["source_unchanged"] == "passed"
    assert not any((argv[0] == "molecule" for argv, _ in scenario.commands))
    assert not scenario.work.exists()


def test_resolved_version_or_manifest_mismatch_fails_before_test(scenario):
    scenario.listed_versions["ansible.posix"] = "9.0.0"
    code, report = run_report(scenario)
    assert code == 1
    assert report["test"] == "not_run"
    assert report["collections"] == {}


def test_wrong_manifest_is_rejected(scenario):
    scenario.manifest_version = "0.9.0"
    code, report = run_report(scenario)
    assert code == 1
    assert report["test"] == "not_run"


def test_test_failure_always_destroys_and_keeps_base_separate(scenario):
    scenario.test_error = subprocess.CalledProcessError(1, ["molecule", "test"])
    code, report = run_report(scenario)
    assert code == 1
    assert report["base_validation"] == "passed"
    assert report["compatibility"] == "failed"
    assert report["cleanup"] == "passed"
    assert scenario.commands[-1][0] == ["molecule", "destroy", "-s", "compat"]


def signal_exit_error(signum):
    process = MagicMock()
    process.communicate.return_value = ("", None)
    process.returncode = -signum
    with patch.object(compat.subprocess, "Popen") as popen:
        popen.return_value.__enter__.return_value = process
        with pytest.raises(compat.TerminationUnconfirmed) as raised:
            RUN_COMMAND(["signal-exited-command"], {}, 1)
    return raised.value


def test_signal_exited_install_retains_work_and_skips_destroy(scenario):
    scenario.install_error = signal_exit_error(signal.SIGKILL)
    code, report = run_report(scenario)
    assert code == 1
    assert report["cleanup"] == "failed"
    assert report["test"] == "not_run"
    assert report["error"] == "TerminationUnconfirmed"
    assert scenario.work.exists()
    assert not any(("destroy" in argv for argv, _ in scenario.commands))


def test_signal_exited_test_retains_work_and_pointer_without_destroy(scenario):
    scenario.test_error = signal_exit_error(signal.SIGTERM)
    code, report = run_report(scenario)
    assert code == 1
    assert report["cleanup"] == "failed"
    assert report["error"] == "TerminationUnconfirmed"
    assert (scenario.work / "molecule/vm-state").exists()
    assert not any(("destroy" in argv for argv, _ in scenario.commands))


def test_timeout_retains_work_without_attempting_destroy(scenario):
    scenario.test_error = compat.TerminationUnconfirmed()
    code, report = run_report(scenario)
    assert code == 1
    assert report["cleanup"] == "failed"
    assert not any(("destroy" in argv for argv, _ in scenario.commands))
    assert (scenario.work / "molecule/vm-state").exists()
    assert "workers may remain" in scenario.stdout.getvalue()
    assert report["source_unchanged"] == "passed"


def test_interrupt_is_aborted_and_skips_destroy(scenario):
    scenario.test_error = KeyboardInterrupt()
    code, report = run_report(scenario)
    assert code == 1
    assert report["result"] == "aborted"
    assert report["cleanup"] == "failed"
    assert report["source_unchanged"] == "passed"
    assert not any(("destroy" in argv for argv, _ in scenario.commands))
    assert (scenario.work / "molecule/vm-state").exists()


def test_install_timeout_retains_work_even_without_a_vm_pointer(scenario):
    scenario.install_error = compat.TerminationUnconfirmed()
    code, report = run_report(scenario)
    assert code == 1
    assert report["cleanup"] == "failed"
    assert report["test"] == "not_run"
    assert scenario.work.exists()
    assert not any((argv[0] == "molecule" for argv, _ in scenario.commands))


def test_detached_worker_survives_group_term_without_racing_destroy(scenario):
    worker = """
import json, os, sys, time
from pathlib import Path
root = Path(sys.argv[1])
deadline = time.monotonic() + 5
while not (root / 'terminate').exists() and time.monotonic() < deadline:
    time.sleep(0.01)
(root / 'worker.json').write_text(json.dumps({
    'separate_session': os.getsid(0) != int(sys.argv[2]),
    'survived_term': (root / 'terminate').exists(),
}))
"""
    parent = """
import os, signal, subprocess, sys
from pathlib import Path
root = Path(sys.argv[1])
signal.signal(signal.SIGTERM, lambda *_: (root / 'terminate').touch())
worker = subprocess.Popen([sys.executable, '-c', sys.argv[2], str(root), str(os.getsid(0))],
                          start_new_session=True)
try:
    worker.wait(timeout=8)
finally:
    if worker.poll() is None:
        worker.kill()
    worker.wait()
    (root / 'reaped').touch()
"""

    def controlled_command(argv, env, timeout):
        if argv[:2] == ["molecule", "test"]:
            (scenario.work / "molecule").mkdir()
            (scenario.work / "molecule/vm-state").write_text("/private/retained-guest")
            return RUN_COMMAND([sys.executable, "-c", parent, str(scenario.work), worker], env, 1)
        return command(scenario, argv, env, timeout)

    with patch.object(compat, "command", side_effect=controlled_command):
        code, report = run_report(scenario)
    assert code == 1
    assert report["cleanup"] == "failed"
    assert report["error"] == "TerminationUnconfirmed"
    assert (scenario.work / "molecule/vm-state").exists()
    assert not any(("destroy" in argv for argv, _ in scenario.commands))
    assert json.loads((scenario.work / "worker.json").read_text()) == {"separate_session": True, "survived_term": True}
    assert (scenario.work / "reaped").exists()


def test_missing_base_marker_never_reports_base_pass(scenario):
    scenario.base = False
    code, report = run_report(scenario)
    assert code == 1
    assert report["base_validation"] == "failed"
    assert report["compatibility"] == "failed"


def test_missing_guest_marker_never_reports_compatibility_pass(scenario):
    scenario.guest = False
    code, report = run_report(scenario)
    assert code == 1
    assert report["base_validation"] == "passed"
    assert report["compatibility"] == "failed"


def test_valid_but_mismatched_guest_release_cannot_pass_compatibility(scenario):
    scenario.releases["base.json"] = "44"
    code, report = run_report(scenario)
    assert code == 1
    assert report["result"] == "failed"
    assert report["base_validation"] == "passed"
    assert report["fedora_release"] == "44"
    assert report["compatibility"] == "failed"
    for field in ("test", "cleanup", "source_unchanged"):
        assert report[field] == "passed", field
    assert not scenario.work.exists()


def test_cleanup_failure_retains_private_pointer(scenario):
    scenario.pointer_remains = True
    scenario.destroy_error = compat.TerminationUnconfirmed()
    code, report = run_report(scenario)
    assert code == 1
    assert report["cleanup"] == "failed"
    assert (scenario.work / "molecule/vm-state").exists()


def test_failed_destroy_retains_work_even_if_pointer_was_removed(scenario):
    scenario.test_error = subprocess.CalledProcessError(1, ["molecule", "test"])
    scenario.destroy_error = subprocess.CalledProcessError(1, ["molecule", "destroy"])
    code, report = run_report(scenario)
    assert code == 1
    assert report["cleanup"] == "failed"
    assert scenario.work.exists()
    assert not (scenario.work / "molecule/vm-state").exists()


def test_successful_destroy_with_remaining_pointer_is_not_confirmation(scenario):
    scenario.pointer_remains = True
    code, report = run_report(scenario)
    assert code == 1
    assert report["cleanup"] == "failed"
    assert (scenario.work / "molecule/vm-state").exists()


def test_source_modification_fails_an_otherwise_successful_run(scenario):
    scenario.modify = True
    code, report = run_report(scenario)
    assert code == 1
    assert report["result"] == "failed"
    assert report["source_unchanged"] == "failed"
    assert report["image"]["sha256_before"] == hashlib.sha256(b"source image").hexdigest()
    assert report["image"]["sha256_after"] == hashlib.sha256(b"modified source").hexdigest()
    for field in ("base_validation", "compatibility", "test", "cleanup"):
        assert report[field] == "passed", field
    assert not scenario.work.exists()


def test_source_modification_is_reported_even_after_test_failure(scenario):
    scenario.modify = True
    scenario.test_error = subprocess.CalledProcessError(1, ["molecule", "test"])
    code, report = run_report(scenario)
    assert code == 1
    assert report["source_unchanged"] == "failed"
    assert report["image"]["sha256_before"] != report["image"]["sha256_after"]


def test_report_does_not_copy_environment_markers_or_exception_contents(scenario):
    scenario.test_error = subprocess.CalledProcessError(1, ["credential-canary"], output="private-key")
    _, report = run_report(scenario)
    rendered = json.dumps(report)
    for secret in ("credential-canary", "SECRET_TOKEN", "private-key", "ssh-key-and-overlay", str(scenario.work)):
        assert secret not in rendered


@pytest.mark.parametrize(
    ("arch", "release"),
    [("x86_64", "45"), ("aarch64", "credential-canary")],
    ids=["x86_64-45", "aarch64-credential-canary"],
)
def test_marker_rejects_wrong_architecture_or_non_numeric_release(scenario, arch, release):
    path = scenario.work / "marker.json"
    path.write_text(json.dumps({"base_validation": "passed", "architecture": arch, "fedora_release": release}))
    with pytest.raises(ValueError, match="Missing or invalid guest verification evidence"):
        compat.marker(path, "base_validation", "aarch64")


def test_positive_exit_remains_an_ordinary_command_failure():
    process = MagicMock()
    process.communicate.return_value = ("", None)
    process.returncode = 1
    with patch.object(compat.subprocess, "Popen") as popen:
        popen.return_value.__enter__.return_value = process
        with pytest.raises(subprocess.CalledProcessError) as raised:
            compat.command(["molecule", "test", "-s", "compat"], {}, 1)
        assert raised.value.returncode == 1


def test_timeout_attempts_graceful_exit_but_never_confirms_worker_shutdown():
    process = MagicMock()
    process.pid = 12345
    process.communicate.side_effect = subprocess.TimeoutExpired(["molecule"], 1)
    with (
        patch.object(compat.subprocess, "Popen") as popen,
        patch.object(compat.os, "killpg") as killpg,
    ):
        popen.return_value.__enter__.return_value = process
        with pytest.raises(compat.TerminationUnconfirmed):
            compat.command(["molecule", "test", "-s", "compat"], {}, 1)
        assert popen.call_args.kwargs["start_new_session"]
        killpg.assert_called_once_with(12345, signal.SIGTERM)
        process.wait.assert_called_once_with(timeout=compat.TERMINATE_TIMEOUT)


def test_graceful_timeout_escalates_only_parent_process_group():
    process = MagicMock()
    process.pid = 12345
    process.communicate.side_effect = KeyboardInterrupt()
    process.wait.side_effect = [subprocess.TimeoutExpired(["molecule"], compat.TERMINATE_TIMEOUT), 0]
    with (
        patch.object(compat.subprocess, "Popen") as popen,
        patch.object(compat.os, "killpg") as killpg,
    ):
        popen.return_value.__enter__.return_value = process
        with pytest.raises(compat.TerminationUnconfirmed):
            compat.command(["molecule", "test", "-s", "compat"], {}, 1)
        assert [call.args for call in killpg.call_args_list] == [(12345, signal.SIGTERM), (12345, signal.SIGKILL)]
        assert process.wait.call_count == 2
