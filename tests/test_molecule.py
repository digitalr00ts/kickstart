"""Validate Molecule contracts against its installed schema, without booting a VM."""

import json
import re
import shlex
import sys
import tempfile
import textwrap
from pathlib import Path
from unittest.mock import PropertyMock, patch

import pytest
import yaml
from molecule.config import Config
from molecule.model.schema_v3 import validate

from ansible_helpers import expected_outcome, run_ansible

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "molecule/default"


@pytest.fixture(params=["qemu"], ids=["qemu"])
def scenario(request):
    path = ROOT / "molecule" / request.param / "molecule.yml"
    return path, yaml.safe_load(path.read_text())


@pytest.mark.ansible
@pytest.mark.parametrize(
    ("stdout", "rc", "timeout"),
    [("running", 0, False), ("degraded", 1, False), ("running", 2, False), ("running", 0, True)],
    ids=["running", "degraded", "command-failure", "timeout"],
)
def test_boot_wait_is_bounded_and_requires_running_state(stdout, rc, timeout):
    tasks = yaml.safe_load((DEFAULT / "verify-common.yml").read_text())
    (boot_task,) = [
        task for task in tasks if task.get("ansible.builtin.command") == "systemctl is-system-running --wait"
    ]
    assert isinstance(boot_task["timeout"], int)
    assert boot_task["timeout"] > 0
    assert boot_task["timeout"] <= 240
    (assert_task,) = [task for task in tasks if task.get("name") == "Assert boot, SSH, filesystem and services"]
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        invocation = directory / "invocation"
        stub = directory / "systemctl"
        stub.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$*\" > {shlex.quote(str(invocation))}\n"
            f"printf '%s\\n' {shlex.quote(stdout)}\n"
            + (f"exec {shlex.quote(sys.executable)} -c 'import time; time.sleep(8)'\n" if timeout else f"exit {rc}\n")
        )
        stub.chmod(0o700)
        events = directory / "events.jsonl"
        (directory / "capture.py").write_text(
            textwrap.dedent(
                f"""\
                import json
                from ansible.plugins.callback import CallbackBase

                class CallbackModule(CallbackBase):
                    CALLBACK_VERSION = 2.0
                    CALLBACK_TYPE = 'stdout'
                    CALLBACK_NAME = 'capture'

                    def record(self, result, status):
                        with open({str(events)!r}, 'a') as stream:
                            stream.write(json.dumps(dict(name=result.task_name,
                                status=status, result=result._result), default=str) + '\\n')

                    def v2_runner_on_ok(self, result):
                        self.record(result, 'ok')

                    def v2_runner_on_failed(self, result, ignore_errors=False):
                        self.record(result, 'failed')

                    def v2_runner_on_skipped(self, result):
                        self.record(result, 'skipped')

                    def v2_runner_on_unreachable(self, result):
                        self.record(result, 'unreachable')
                """
            )
        )
        # Execute the original tasks; shorten only the timeout safety case.
        playbook = directory / "playbook.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "become": False,
                        # Only module execution sees the stub-only PATH, not connection setup.
                        "environment": {"PATH": str(directory)},
                        "vars": {
                            "ansible_python_interpreter": sys.executable,
                            "ssh_identity": {"stdout": "admin"},
                            "privileged_identity": {"stdout": "root"},
                            "failed_services": {"stdout": ""},
                            "efi_boot": {"stat": {"exists": True}},
                            "root_filesystem": {"stdout": "btrfs"},
                            "python_version": {"stdout": "Python 3", "stderr": ""},
                            "ansible_facts": {
                                "distribution": "Fedora",
                                "services": {
                                    name + ".service": {"state": "running"}
                                    for name in ("sshd", "NetworkManager", "firewalld")
                                },
                            },
                        },
                        "tasks": [dict(boot_task, timeout=5) if timeout else boot_task, assert_task],
                    }
                ]
            )
        )
        result = run_ansible(
            directory,
            playbook,
            {
                "ANSIBLE_CALLBACK_PLUGINS": str(directory),
                "ANSIBLE_STDOUT_CALLBACK": "capture",
            },
            timeout=30,
        )
        assert events.exists(), repr(result)
        recorded = [json.loads(line) for line in events.read_text().splitlines()]
        details = str(recorded) + result.stdout + result.stderr
        assert invocation.exists(), details
        assert invocation.read_text().strip() == "is-system-running --wait"
        boot_fails = rc == 2 or timeout
        expected = [(boot_task["name"], "failed" if boot_fails else "ok")]
        if not boot_fails:
            expected.append((assert_task["name"], "ok" if rc == 0 else "failed"))
        assert [(event["name"], event["status"]) for event in recorded] == expected, details
        assert result.returncode == (0 if rc == 0 and not timeout else 2), details
        if timeout:
            assert "Timed out" in recorded[0]["result"]["msg"], details
            assert recorded[0]["result"]["timedout"]["period"] == 5, details
        else:
            assert recorded[0]["result"]["rc"] == rc, details
            assert recorded[0]["result"]["stdout"] == stdout, details
            assert not (recorded[0]["result"]["changed"]), details


@pytest.mark.ansible
@pytest.mark.parametrize(
    "connection", [None, "10.0.2.2 45678 10.0.2.15 22"], ids=["missing-connection", "checker-failure"]
)
def test_security_tasks_fail_on_missing_connection_or_checker_failure(connection):
    tasks = yaml.safe_load((DEFAULT / "verify-common.yml").read_text())
    security_tasks = [
        task
        for task in tasks
        if task.get("register") == "guest_ssh_connection"
        or "verify-security.py" in str(task.get("ansible.builtin.command", ""))
    ]
    assert len(security_tasks) == 2
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        receipt = directory / "checker.json"
        # Exercise the original task wiring, but never run the privileged guest checker locally.
        (directory / "verify-security.py").write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            f"Path({str(receipt)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            "sys.exit(17)\n"
        )
        (directory / "python3").symlink_to(sys.executable)
        environment = {"PATH": str(directory)}
        if connection is not None:
            environment["SSH_CONNECTION"] = connection
        playbook = directory / "playbook.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "become": False,
                        "environment": environment,
                        "vars": {"ansible_python_interpreter": sys.executable},
                        "tasks": security_tasks,
                    }
                ]
            )
        )
        result = run_ansible(directory, playbook, {"SSH_CONNECTION": None}, timeout=30)
        details = result.stdout + result.stderr
        assert result.returncode == 2, details
        assert "failed=1" in details
        if connection is None:
            assert not (receipt.exists()), details
            assert "SSH_CONNECTION" in details
        else:
            assert receipt.exists(), details
            assert json.loads(receipt.read_text()) == [connection]


@pytest.mark.ansible
def test_selinux_requires_effective_enforcing_mode_without_repair():
    tasks = yaml.safe_load((DEFAULT / "verify-common.yml").read_text())
    (read_task,) = [task for task in tasks if "ansible.builtin.slurp" in task]
    assert read_task["ansible.builtin.slurp"] == {"src": "/sys/fs/selinux/enforce"}
    (assert_task,) = [
        task for task in tasks if "selinux_enforcement.content" in str(task.get("ansible.builtin.assert", ""))
    ]
    assert read_task["register"] == "selinux_enforcement"
    assert tasks.index(read_task) < tasks.index(assert_task)
    assert assert_task["ansible.builtin.assert"]["that"] == ["selinux_enforcement.content | b64decode | trim == '1'"]
    for task in (read_task, assert_task):
        assert not ({"when", "ignore_errors", "failed_when", "changed_when"} & task.keys())
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        invocation = directory / "forbidden-invocations"
        for tool in (
            "setenforce",
            "semanage",
            "restorecon",
            "setsebool",
            "getenforce",
            "sestatus",
            "dnf",
            "dnf5",
            "yum",
            "rpm",
            "systemctl",
        ):
            stub = directory / tool
            stub.write_text(
                f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(tool)} >> {shlex.quote(str(invocation))}\nexit 97\n"
            )
            stub.chmod(0o700)
        checks, sources = [], []
        for case, content in enumerate(("1\n", "0\n", "enforcing\n", "", None)):
            enforce = directory / f"enforce-{case}"
            if content is not None:
                enforce.write_text(content)
            sources.append((enforce, content))
            valid = content == "1\n"
            checks.extend(
                expected_outcome(
                    f"SELinux enforcement {case}",
                    [dict(read_task, **{"ansible.builtin.slurp": {"src": str(enforce)}}), assert_task],
                    error=None
                    if valid
                    else ("File not found" if content is None else "Effective SELinux mode must be enforcing"),
                    failed_task=None if valid else (read_task if content is None else assert_task)["name"],
                    environment={"PATH": str(directory)},
                )
            )
        playbook = directory / "playbook.yml"
        playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": checks}]))
        result = run_ansible(directory, playbook)
        details = result.stdout + result.stderr
        assert result.returncode == 0, details
        assert "changed=0" in details
        assert "failed=0" in details
        assert "skipped=0" in details
        assert re.search("rescued=4\\s", details)
        assert not (invocation.exists()), details
        for enforce, content in sources:
            if content is None:
                assert not (enforce.exists()), details
            else:
                assert enforce.read_text() == content


def test_installed_schema_and_default_driver(scenario):
    (_path, config) = scenario
    assert validate(config) == []
    assert config["driver"]["name"] == "default"
    assert config["driver"]["options"]["managed"]


def test_lifecycle_reaches_verification_and_finishes_with_cleanup(scenario):
    (path, config) = scenario
    sequence = config["scenario"]["test_sequence"]
    assert sequence.index("create") < sequence.index("converge")
    assert sequence.index("converge") < sequence.index("verify")
    assert sequence[-1] == "destroy"
    assert not (config["dependency"]["enabled"])
    for action in ("create", "converge", "verify", "destroy"):
        relative = config["provisioner"].get("playbooks", {}).get(action, action + ".yml")
        assert (path.parent / relative).resolve() == (DEFAULT / f"{action}.yml").resolve()
    for action in ("converge", "verify"):
        (play,) = yaml.safe_load((DEFAULT / f"{action}.yml").read_text())
        assert play["hosts"] == "molecule"
    (verify,) = yaml.safe_load((DEFAULT / "verify.yml").read_text())
    assert any(task.get("ansible.builtin.include_tasks") == "verify-common.yml" for task in verify["tasks"])


def test_instance_config_populates_actual_driver_inventory(scenario):
    with tempfile.TemporaryDirectory() as temporary:
        instance_config = Path(temporary) / "instance_config.yml"
        instance_config.write_text(
            json.dumps(
                [
                    {
                        "instance": "instance",
                        "address": "127.0.0.1",
                        "port": 2345,
                        "user": "admin",
                        "identity_file": str(Path(temporary) / "id_ed25519"),
                    }
                ]
            )
        )
        (path, _) = scenario
        config = Config(str(path))
        with patch.object(
            type(config.driver),
            "instance_config",
            new_callable=PropertyMock,
            return_value=str(instance_config),
        ):
            host = config.provisioner.inventory["molecule"]["hosts"]["instance"]
        assert host["ansible_host"] == "127.0.0.1"
        assert host["ansible_port"] == 2345
        assert host["ansible_user"] == "admin"
        assert host["ansible_private_key_file"] == str(Path(temporary) / "id_ed25519")
        assert "IdentitiesOnly=yes" in host["ansible_ssh_common_args"]


@pytest.mark.parametrize(
    ("action", "command"), [("create", "start"), ("destroy", "destroy")], ids=["create-start", "destroy"]
)
def test_local_lifecycle_calls_shared_python_runner(action, command):
    play = yaml.safe_load((DEFAULT / f"{action}.yml").read_text())[0]
    assert play["hosts"] == "localhost"
    assert not (play["gather_facts"])
    (command_task,) = [task for task in play["tasks"] if "ansible.builtin.command" in task]
    argv = command_task["ansible.builtin.command"]["argv"]
    assert argv == [
        "{{ ansible_playbook_python }}",
        "{{ lookup('env', 'MOLECULE_PROJECT_DIRECTORY') }}/scripts/vm-test.py",
        command,
    ]


@pytest.mark.parametrize(
    "filename", ["converge.yml", "verify.yml", "verify-common.yml"], ids=["converge", "verify", "verify-common"]
)
def test_guest_checks_use_only_approved_read_only_operations(filename):
    allowed_modules = {
        "ansible.builtin.assert",
        "ansible.builtin.command",
        "ansible.builtin.include_tasks",
        "ansible.builtin.package_facts",
        "ansible.builtin.service_facts",
        "ansible.builtin.setup",
        "ansible.builtin.slurp",
        "ansible.builtin.stat",
        "ansible.builtin.wait_for_connection",
    }
    allowed_commands = {
        "id -un",
        "systemctl is-system-running --wait",
        "systemctl --failed --no-legend --plain --no-pager",
        "findmnt -n -o FSTYPE /",
        "python3 --version",
        "dnf --version",
    }
    document = yaml.safe_load((DEFAULT / filename).read_text())
    if filename == "verify-common.yml":
        tasks = document
        (capture,) = [task for task in tasks if task.get("register") == "guest_ssh_connection"]
        (checker,) = [task for task in tasks if "verify-security.py" in str(task.get("ansible.builtin.command", ""))]
        assert tasks.index(capture) < tasks.index(checker)
        assert checker["ansible.builtin.command"]["argv"][-1] == "{{ guest_ssh_connection.stdout | trim }}"
        for required in (capture, checker):
            assert not ({"when", "ignore_errors", "failed_when"} & required.keys())
    else:
        tasks = []
        for play in document:
            # Keep this guard scoped to the flat task lists it actually inspects.
            for section in ("pre_tasks", "post_tasks", "handlers", "roles"):
                assert not (play.get(section)), f"Unchecked {section} in {filename}"
            tasks.extend(play["tasks"])
    for task in tasks:
        modules = {key for key in task if "." in key}
        assert len(modules) == 1
        assert modules <= allowed_modules, modules
        if "ansible.builtin.command" in task:
            command = task["ansible.builtin.command"]
            if isinstance(command, dict):
                argv = command["argv"]
                assert argv[:2] == ["python3", "-c"]
                if task.get("register") == "guest_ssh_connection":
                    assert argv[2:] == ["import os; print(os.environ['SSH_CONNECTION'])"]
                    assert not (task["become"])
                else:
                    assert argv[2:] == [
                        "{{ lookup('ansible.builtin.file', playbook_dir ~ '/verify-security.py') }}",
                        "{{ guest_ssh_connection.stdout | trim }}",
                    ]
                    assert task["no_log"]
            else:
                assert command in allowed_commands
            assert not (task["changed_when"])
        if "ansible.builtin.include_tasks" in task:
            assert task["ansible.builtin.include_tasks"] == "verify-common.yml"
