"""Exercise compatibility wiring and fail-closed checks without a guest or collection downloads."""

import base64
import copy
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml
from molecule.model.schema_v3 import validate

from ansible_helpers import COMPAT, expected_outcome, run_ansible

ROOT = Path(__file__).resolve().parents[1]
PROTECTED_POLICY = [
    {"path": "/etc/ssh", "type": "directory", "mode": "0755"},
    {"path": "/etc/shadow", "type": "file", "mode": "0000"},
    {"path": "/etc/sudoers", "type": "file", "mode": "0440"},
]


def load(name):
    return yaml.safe_load((COMPAT / name).read_text())


def test_schema_lifecycle_and_isolated_dependencies():
    config = load("molecule.yml")
    assert validate(config) == []
    assert not config["dependency"]["enabled"]
    assert config["provisioner"]["env"] == {"ANSIBLE_COLLECTIONS_PATH": "${COMPAT_COLLECTIONS_PATH}"}
    assert config["provisioner"]["playbooks"] == {"destroy": "../default/destroy.yml"}
    assert config["scenario"]["test_sequence"] == [
        "destroy",
        "syntax",
        "create",
        "prepare",
        "converge",
        "side_effect",
        "idempotence",
        "verify",
        "destroy",
    ]
    argv = load("create.yml")[0]["tasks"][0]["ansible.builtin.command"]["argv"]
    assert argv[-2:] == ["start", "--allow-network"]
    assert "scripts/vm-test.py" in argv[1]
    converge = load("converge.yml")[0]
    assert not converge["gather_facts"]
    assert "tasks" not in converge
    assert len(converge["roles"]) == 1
    assert converge["roles"][0] == {
        "role": "drts.casc.fedora_minimal",
        "fedora_minimal_packages_install": [],
        "fedora_minimal_ssh_port": 22,
        "fedora_minimal_ssh_permit_root_login": False,
        "fedora_minimal_ssh_password_authentication": False,
        "fedora_minimal_ssh_allowed_groups": [],
        "fedora_minimal_services_enabled": ["chronyd", "rsyslog"],
        "fedora_minimal_security_aide_init": True,
        "fedora_minimal_security_apply_kernel_sysctl": True,
    }


def test_reports_follow_verification_and_snapshot_is_controller_only():
    assert load("prepare.yml")[0]["ansible.builtin.import_playbook"] == "../default/verify.yml"
    verify = load("verify.yml")
    assert verify[0]["tasks"][0]["ansible.builtin.meta"] == "reset_connection"
    assert verify[1]["ansible.builtin.import_playbook"] == "../default/verify.yml"
    assert len(verify) == 3
    assert [next(key for key in task if key.startswith("ansible.builtin.")) for task in verify[2]["tasks"]] == [
        "ansible.builtin.include_tasks",
        "ansible.builtin.setup",
        "ansible.builtin.copy",
    ]
    assert verify[2]["tasks"][0]["ansible.builtin.include_tasks"] == "tasks/verify/outcomes.yml"
    for filename, variable, outcome in (
        ("prepare.yml", "COMPAT_BASE_REPORT", "base_validation"),
        ("verify.yml", "COMPAT_GUEST_REPORT", "verification"),
    ):
        task = load(filename)[-1]["tasks"][-1]
        assert task["delegate_to"] == "localhost"
        assert not task["become"]
        assert task["ansible.builtin.copy"]["mode"] == "0600"
        assert variable in task["ansible.builtin.copy"]["dest"]
        assert outcome in task["ansible.builtin.copy"]["content"]
    snapshot = load("side_effect.yml")[0]["tasks"]
    assert snapshot[1]["ansible.builtin.stat"]["checksum_algorithm"] == "sha256"
    assert snapshot[-1]["delegate_to"] == "localhost"
    assert set(snapshot[-1]["ansible.builtin.copy"]) == {"dest", "content", "mode"}
    assert all(
        next(key for key in task if key.startswith("ansible.builtin."))
        in {
            "ansible.builtin.include_tasks",
            "ansible.builtin.stat",
            "ansible.builtin.assert",
            "ansible.builtin.copy",
        }
        for task in snapshot
    )


def test_native_policy_checks_precede_compatibility_evidence():
    tasks = load("tasks/verify/outcomes.yml")
    includes = [task["ansible.builtin.include_tasks"] for task in tasks if "ansible.builtin.include_tasks" in task]
    assert includes == ["sudo.yml", "persisted.yml", "shells.yml", "hostkeys.yml", "aide.yml"]
    report_tasks = load("verify.yml")[-1]["tasks"]
    assert report_tasks[0]["ansible.builtin.include_tasks"] == "tasks/verify/outcomes.yml"
    assert "ansible.builtin.copy" in report_tasks[-1]


@pytest.mark.ansible
def test_aide_listing_gates_both_checksum_stages():  # noqa: PLR0915 -- Keep both real downstream stages visible.
    validation = load("tasks/verify/aide.yml")[0]
    command = validation["ansible.builtin.shell"]
    assert shlex.split(command) == [
        "/usr/sbin/aide",
        "--list",
        "--config=/etc/aide.conf",
        "--before=database_in=file:/var/lib/aide/aide.db.gz",
        ">",
        "/dev/null",
    ]
    assert not validation["changed_when"]
    assert "failed_when" not in validation
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        database = directory / "aide.db.gz"
        database.write_bytes(b"disposable database fixture\n")
        digest = hashlib.sha256(database.read_bytes()).hexdigest()
        baseline = directory / "expected.sha256"
        baseline.write_text(digest)
        checks, outputs = [], []
        for stage, filename in enumerate(("side_effect.yml", "tasks/verify/outcomes.yml")):
            tasks = load(filename)[0]["tasks"] if filename == "side_effect.yml" else load(filename)
            index = next(
                i for i, task in enumerate(tasks) if task.get("ansible.builtin.include_tasks", "").endswith("aide.yml")
            )
            assert "ansible.builtin.stat" in tasks[index + 1]
            for status in (0, 1, 24):
                root = directory / f"stage-{stage}-{status}"
                root.mkdir()
                aide = root / "aide"
                aide.write_text(
                    f"#!{sys.executable}\nimport sys\n"
                    f"assert sys.argv[1:] == ['--list', '--config={root / 'aide.conf'}', "
                    f"'--before=database_in=file:{database}']\n"
                    "print('private database listing')\n"
                    f"print('database diagnostic', file=sys.stderr)\nsys.exit({status})\n"
                )
                aide.chmod(0o700)
                shared = copy.deepcopy(validation)
                shared["ansible.builtin.shell"] = (
                    command.replace("/usr/sbin/aide", shlex.quote(str(aide)))
                    .replace("/etc/aide.conf", shlex.quote(str(root / "aide.conf")))
                    .replace("/var/lib/aide/aide.db.gz", shlex.quote(str(database)))
                )
                included = root / tasks[index]["ansible.builtin.include_tasks"]
                included.parent.mkdir(parents=True, exist_ok=True)
                included.write_text(yaml.safe_dump([shared]))
                output = root / ("baseline.sha256" if stage == 0 else "guest.json")
                outputs.append((output, stage, status == 0))
                downstream = copy.deepcopy(tasks[index + 1 :])
                downstream[0]["ansible.builtin.stat"]["path"] = str(database)
                if stage == 0:
                    downstream[-1]["ansible.builtin.copy"]["dest"] = str(output)
                else:
                    report = copy.deepcopy(load("verify.yml")[-1]["tasks"][-1])
                    report["ansible.builtin.copy"]["dest"] = str(output)
                    downstream.append(report)
                register = downstream[0]["register"]
                checks.append({"ansible.builtin.set_fact": {register: {"unreached": True}}})
                checks.extend(
                    expected_outcome(
                        f"AIDE stage {stage} status {status}",
                        [
                            {**tasks[index], "ansible.builtin.include_tasks": str(included)},
                            *downstream,
                        ],
                        error="database diagnostic" if status else None,
                        failed_task=validation["name"] if status else None,
                    )
                )
                checks.append(
                    {
                        "ansible.builtin.assert": {
                            "that": (
                                f"{register} == {{'unreached': true}}"
                                if status
                                else f"{register}.stat.checksum == '{digest}'"
                            )
                        }
                    }
                )
        playbook = directory / "check.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "gather_facts": False,
                        "vars": {"ansible_facts": {"distribution_version": "45", "architecture": "aarch64"}},
                        "tasks": checks,
                    }
                ]
            )
        )
        completed = run_ansible(directory, playbook, {"COMPAT_AIDE_BASELINE": str(baseline)})
        details = completed.stdout + completed.stderr
        assert completed.returncode == 0, details
        assert "private database listing" not in details
        assert re.search(r"rescued=4\s", details), details
        for output, stage, expected in outputs:
            assert output.exists() == expected, details
            if expected:
                assert output.stat().st_mode & 0o777 == 0o600
                if stage == 0:
                    assert output.read_text() == digest
                else:
                    assert json.loads(output.read_text()) == {
                        "verification": "passed",
                        "fedora_release": "45",
                        "architecture": "aarch64",
                    }
        assert database.read_bytes() == b"disposable database fixture\n"
        assert baseline.read_text() == digest


def test_real_aide_lists_valid_database_and_rejects_garbage():
    aide = shutil.which("aide")
    if not aide:
        pytest.skip("AIDE unavailable; shared-task gating tests still run")
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        database = directory / "aide.db.gz"
        watched = directory / "watched"
        watched.write_text("fixture")
        config = directory / "aide.conf"
        config.write_text(
            f"database_in=file:{database}\ndatabase_out=file:{database}\nreport_url=stdout\n{watched} p\n"
        )
        initialized = subprocess.run(  # noqa: S603 -- Initialize only a temporary fixture database.
            [aide, "--init", f"--config={config}"], capture_output=True, text=True, check=False, timeout=30
        )
        assert initialized.returncode == 0, initialized.stdout + initialized.stderr
        command = load("tasks/verify/aide.yml")[0]["ansible.builtin.shell"]
        command = command.replace("/usr/sbin/aide", shlex.quote(aide))
        command = command.replace("--config=/etc/aide.conf", shlex.quote(f"--config={config}"))
        command = command.replace(
            "--before=database_in=file:/var/lib/aide/aide.db.gz",
            shlex.quote(f"--before=database_in=file:{database}"),
        )
        for valid in (True, False):
            if not valid:
                database.write_bytes(b"nonempty garbage is not an AIDE database\n")
            completed = subprocess.run(  # noqa: S603 -- Execute the fixed shared task against temporary fixtures.
                ["/bin/sh", "-c", command], capture_output=True, text=True, check=False, timeout=30
            )
            assert (completed.returncode == 0) == valid, completed.stderr
            assert completed.stdout == ""


def test_independent_access_checks_use_inventory_and_actual_sftp_get():
    tasks = load("tasks/verify/outcomes.yml")
    checks = [task for task in tasks if task.get("delegate_to") == "localhost"]
    assert len(checks) == 2
    for task in checks:
        argv = task["ansible.builtin.command"]["argv"]
        assert "ControlMaster=no" in argv
        assert "ControlPath=none" in argv
        assert "BatchMode=yes" in argv
        assert "{{ ansible_private_key_file }}" in argv
        assert "{{ ansible_port | string }}" in argv
        assert "admin@127.0.0.1" in argv
        assert not task["become"]
        assert not task["changed_when"]
    assert 'test "$(umask)" = 0027' in checks[0]["ansible.builtin.command"]["argv"][-1]
    assert checks[1]["ansible.builtin.command"]["stdin"] == "get /etc/os-release /dev/null"


@pytest.mark.parametrize("mask", ["0027", "0022", "0000", "0077"], ids=["policy", "permissive", "open", "restrictive"])
def test_independent_ssh_remote_command_requires_noninteractive_umask(mask):
    task = next(task for task in load("tasks/verify/outcomes.yml") if task.get("register") == "independent_ssh")
    remote = task["ansible.builtin.command"]["argv"][-1]
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        for executable, identity in (("id", "admin"), ("sudo", "root")):
            shim = directory / executable
            shim.write_text(f"#!/bin/sh\nprintf '%s\\n' '{identity}'\n")
            shim.chmod(0o700)
        completed = subprocess.run(  # noqa: S603 -- Execute the real remote expression with local identity shims.
            ["/bin/sh", "-c", f"umask {mask}; {remote}"],
            env={**os.environ, "PATH": str(directory)},
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert (completed.returncode == 0) == (mask == "0027"), completed.stdout + completed.stderr
        assert completed.stdout.strip() == ("root" if mask == "0027" else "")


@pytest.mark.ansible
def test_local_access_shims_propagate_ssh_and_sftp_failures():
    tasks = [
        task
        for task in load("tasks/verify/outcomes.yml")
        if task.get("delegate_to") == "localhost" or task["name"] == "Assert fresh sudo identity"
    ]
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        checks = []
        cases = [("success", "none"), ("ssh-failure", "ssh"), ("sftp-failure", "sftp")]
        for name, failed_command in cases:
            case_directory = directory / name
            case_directory.mkdir()
            for command in ("ssh", "sftp"):
                receipt = case_directory / f"{command}.json"
                shim = case_directory / command
                shim.write_text(
                    f"#!{sys.executable}\nimport json, sys\nfrom pathlib import Path\n"
                    f"stdin = sys.stdin.read() if {command == 'sftp'!r} else ''\n"
                    f"Path({str(receipt)!r}).write_text(json.dumps([sys.argv[1:], stdin]))\n"
                    f"print({'root' if command == 'ssh' else ''!r})\n"
                    f"sys.exit({19 if failed_command == command else 0})\n"
                )
                shim.chmod(0o700)
            checks.append(
                {
                    "ansible.builtin.set_fact": {
                        "ansible_port": 2345,
                        "ansible_private_key_file": "/private/key",
                        "independent_ssh": {},
                    }
                }
            )
            checks.extend(
                expected_outcome(
                    name,
                    copy.deepcopy(tasks),
                    error=None if failed_command == "none" else "non-zero return code",
                    failed_task=None
                    if failed_command == "none"
                    else tasks[0 if failed_command == "ssh" else 2]["name"],
                    environment={"PATH": str(case_directory)},
                )
            )
        playbook = directory / "access.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "gather_facts": False,
                        "tasks": checks,
                    }
                ]
            )
        )
        result = run_ansible(directory, playbook)
        details = result.stdout + result.stderr
        assert result.returncode == 0, details
        assert re.search(r"rescued=2\s", details), details
        for name, failed_command in cases:
            assert f"TASK [Require outcome: {name}]" in details, details
            case_directory = directory / name
            assert (case_directory / "ssh.json").exists(), (name, details)
            receipt = case_directory / "sftp.json"
            assert receipt.exists() == (failed_command != "ssh"), (name, details)
            for command in ("ssh", "sftp"):
                receipt = case_directory / f"{command}.json"
                if receipt.exists():
                    argv, stdin = json.loads(receipt.read_text())
                    assert "2345" in argv, name
                    assert "/private/key" in argv, name
                    if command == "sftp":
                        assert stdin.strip() == "get /etc/os-release /dev/null", name


@pytest.mark.ansible
def test_imported_base_play_resolves_real_checker_and_failure_blocks_report():
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        receipt = directory / "checker.txt"
        report = directory / "base.json"
        shim = directory / "python3"
        shim.write_text(
            f"#!{sys.executable}\nimport os, sys\nfrom pathlib import Path\n"
            "if len(sys.argv) > 2 and 'sshd' in sys.argv[2]:\n"
            f"    Path({str(receipt)!r}).write_text(sys.argv[2])\n    sys.exit(17)\n"
            f"os.execv({sys.executable!r}, [{sys.executable!r}, *sys.argv[1:]])\n"
        )
        shim.chmod(0o700)
        playbook = directory / "import.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "gather_facts": False,
                        "tasks": [{"ansible.builtin.add_host": {"name": "localhost", "groups": "molecule"}}],
                    },
                    {"ansible.builtin.import_playbook": str(COMPAT / "prepare.yml")},
                ]
            )
        )
        result = run_ansible(
            directory,
            playbook,
            {
                "PATH": f"{directory}:/usr/bin:/bin",
                "SSH_CONNECTION": "10.0.2.2 45000 10.0.2.15 22",
                "COMPAT_BASE_REPORT": str(report),
            },
        )
        details = result.stdout + result.stderr
        assert result.returncode == 2, details
        assert receipt.exists(), details
        assert receipt.read_text() == (ROOT / "molecule/default/verify-security.py").read_text().rstrip()
        assert not report.exists(), details


@pytest.mark.ansible
def test_real_verify_chain_blocks_success_marker_when_outcomes_fail():
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        scenario = directory / "molecule/compat"
        default = directory / "molecule/default"
        scenario.mkdir(parents=True)
        default.mkdir()
        for filename in ("verify.yml", "tasks/verify/outcomes.yml"):
            destination = scenario / filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(COMPAT / filename, destination)
        # Stub only the shared guest checks; execute the compatibility chain unchanged.
        (default / "verify.yml").write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "molecule",
                        "gather_facts": False,
                        "tasks": [
                            {
                                "name": "Supply successful base verification facts",
                                "ansible.builtin.set_fact": {
                                    "ansible_facts": {
                                        "distribution_version": "45",
                                        "architecture": "aarch64",
                                        "packages": {},
                                    }
                                },
                            }
                        ],
                    }
                ]
            )
        )
        playbook = directory / "verify.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "gather_facts": False,
                        "tasks": [{"ansible.builtin.add_host": {"name": "localhost", "groups": "molecule"}}],
                    },
                    {"ansible.builtin.import_playbook": str(scenario / "verify.yml")},
                ]
            )
        )
        report = directory / "guest.json"
        result = run_ansible(directory, playbook, {"COMPAT_GUEST_REPORT": str(report)})
        details = result.stdout + result.stderr
        assert result.returncode == 2, details
        assert "TASK [Supply successful base verification facts]" in result.stdout
        assert "TASK [Assert role packages are installed]" in result.stdout
        assert "(item=openssh-server)" in result.stdout
        assert "TASK [Write private controller compatibility evidence" not in result.stdout
        assert not report.exists(), details


@pytest.mark.ansible
def test_protected_paths_require_explicit_types_without_reading_contents():  # noqa: PLR0912, PLR0915 -- Explicit metadata cases.
    tasks = load("tasks/verify/outcomes.yml")
    inspect = next(task for task in tasks if task["name"] == "Inspect protected paths")
    validate = next(task for task in tasks if task["name"] == "Assert protected ownership and permissions")
    for flag in ("follow", "get_checksum", "get_mime", "get_attributes"):
        assert inspect["ansible.builtin.stat"][flag] is False
    assert sorted(inspect["loop"], key=lambda item: item["path"]) == sorted(
        PROTECTED_POLICY, key=lambda item: item["path"]
    )
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        checks = []
        cases = [
            *[(policy, "valid") for policy in PROTECTED_POLICY],
            (PROTECTED_POLICY[0], "wrong-type"),
            (PROTECTED_POLICY[1], "wrong-type"),
            *[(PROTECTED_POLICY[1], case) for case in ("symlink", "dangling", "missing", "uid", "gid", "mode")],
        ]
        snapshots = {}
        for index, (policy, case) in enumerate(cases):
            kind = policy["type"]
            if case == "wrong-type":
                kind = "file" if kind == "directory" else "directory"
            elif case in {"symlink", "dangling", "missing"}:
                kind = case
            ownership = {"uid": int(case == "uid"), "gid": int(case == "gid")}
            mode = policy["mode"] if case != "mode" else f"{int(policy['mode'], 8) ^ 0o020:04o}"
            valid = case == "valid"
            source = directory / f"protected-{index}"
            if kind == "directory":
                source.mkdir()
            elif kind in {"symlink", "dangling"}:
                target = directory / f"target-{index}"
                if kind == "symlink":
                    if policy["type"] == "directory":
                        target.mkdir()
                    else:
                        target.write_text("private fixture contents")
                    target.chmod(int(policy["mode"], 8))
                source.symlink_to(target, target_is_directory=policy["type"] == "directory")
            elif kind == "file":
                source.write_text("private fixture contents")
            if kind in {"directory", "file"}:
                source.chmod(int(mode, 8))
            probe = copy.deepcopy(inspect)
            probe["loop"] = [{**policy, "path": str(source)}]
            snapshots[source] = source.lstat() if kind != "missing" else None
            checks.extend(
                [
                    {"ansible.builtin.set_fact": {"protected_case_passed": False}},
                    {
                        "name": f"Validate protected fixture {index}",
                        "block": [
                            probe,
                            {
                                "name": "Substitute fixture ownership only",
                                "ansible.builtin.set_fact": {
                                    "protected_paths": {
                                        "results": "{{ protected_paths.results | map('combine', "
                                        + json.dumps({"stat": ownership})
                                        + ", recursive=true) | list }}",
                                    }
                                },
                            },
                            validate,
                            {"ansible.builtin.set_fact": {"protected_case_passed": True}},
                        ],
                        "rescue": [
                            {
                                "ansible.builtin.assert": {
                                    "that": [
                                        "not " + str(valid).lower(),
                                        "ansible_failed_task.name == 'Assert protected ownership and permissions'",
                                    ]
                                }
                            }
                        ],
                    },
                    {"ansible.builtin.assert": {"that": f"protected_case_passed == {str(valid).lower()}"}},
                ]
            )
        playbook = directory / "protected.yml"
        playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": checks}]))
        completed = run_ansible(directory, playbook, timeout=120)
        details = completed.stdout + completed.stderr
        assert completed.returncode == 0, details
        assert "changed=0" in details
        assert "private fixture contents" not in details
        assert re.search(r"rescued=8\s", details), details
        for source, before in snapshots.items():
            if before is None:
                assert not source.exists()
            else:
                after = source.lstat()
                assert (after.st_mode, after.st_uid, after.st_gid, after.st_mtime_ns, after.st_ctime_ns) == (
                    before.st_mode,
                    before.st_uid,
                    before.st_gid,
                    before.st_mtime_ns,
                    before.st_ctime_ns,
                )
            if source.is_dir() and not source.is_symlink():
                source.chmod(0o755)


@pytest.mark.ansible
def test_live_core_policy_uses_slurp_and_rejects_invalid_or_missing_values():
    tasks = load("tasks/verify/outcomes.yml")
    index = next(i for i, task in enumerate(tasks) if task["name"] == "Read live core dump policy")
    read = tasks[index]
    assert read["ansible.builtin.slurp"] == {"src": "/proc/sys/kernel/core_pattern"}
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        checks = []
        for case, value in enumerate((b"|/bin/false\n", b"core\n", b"", None)):
            source = directory / f"core_pattern-{case}"
            if value is not None:
                source.write_bytes(value)
            probe = copy.deepcopy(read)
            probe["ansible.builtin.slurp"]["src"] = str(source)
            valid = value == b"|/bin/false\n"
            checks.extend(
                expected_outcome(
                    f"Live core pattern {case}",
                    [probe, tasks[index + 1]],
                    error=None if valid else ("File not found" if value is None else "Assertion failed"),
                    failed_task=None if valid else (read if value is None else tasks[index + 1])["name"],
                )
            )
        playbook = directory / "check.yml"
        playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": checks}]))
        completed = run_ansible(directory, playbook)
        details = completed.stdout + completed.stderr
        assert completed.returncode == 0, details
        assert "changed=0" in details
        assert re.search(r"rescued=3\s", details), details


@pytest.mark.ansible
def test_outcome_assertions_accept_valid_and_reject_invalid_results():
    tasks = [task for task in load("tasks/verify/outcomes.yml") if "ansible.builtin.assert" in task]
    facts = {
        "packages": {name: [] for name in ["openssh-server", "chrony", "rsyslog", "sudo", "aide", "procps-ng"]},
        "services": {
            name: {"state": "running", "status": "enabled"} for name in ["chronyd.service", "rsyslog.service"]
        },
    }
    variables = {
        "ansible_facts": facts,
        "ansible_host": "127.0.0.1",
        "ansible_user": "admin",
        "ansible_port": 2222,
        "ansible_private_key_file": "/private/test-key",
        "independent_ssh": {"stdout": "root"},
        "core_pattern": {"content": base64.b64encode(b"|/bin/false\n").decode()},
        "protected_paths": {
            "results": [
                {
                    "stat": {
                        "exists": True,
                        "isdir": policy["type"] == "directory",
                        "isreg": policy["type"] == "file",
                        "uid": 0,
                        "gid": 0,
                        "mode": policy["mode"],
                    },
                    "item": policy,
                }
                for policy in PROTECTED_POLICY
            ]
        },
        "aide_after": {"stat": {"isreg": True, "size": 10, "checksum": "a" * 64}},
    }
    invalid = {
        "ansible_host": "192.0.2.1",
        "independent_ssh": {"stdout": "admin"},
        "core_pattern": {"content": base64.b64encode(b"core\n").decode()},
        "aide_after": {"stat": {"isreg": True, "size": 10, "checksum": "b" * 64}},
    }
    bad_services = copy.deepcopy(facts)
    bad_services["services"]["chronyd.service"]["status"] = "disabled"
    cases = [
        ("valid", {}),
        *[(key, {key: value}) for key, value in invalid.items()],
        ("disabled service", {"ansible_facts": bad_services}),
    ]
    cases.append(("missing AIDE", {"aide_after": {"stat": {"exists": False}}}))
    scenario_ids = [
        "valid",
        "remote-host",
        "sudo-identity",
        "core-pattern",
        "aide-checksum",
        "disabled-service",
        "missing-aide",
    ]
    failed_tasks = {
        "ansible_host": "Require disposable loopback inventory for independent access checks",
        "independent_ssh": "Assert fresh sudo identity",
        "core_pattern": "Assert live core dumps are disabled",
        "aide_after": "Assert second converge preserves active AIDE baseline",
        "disabled service": "Assert role services are enabled and running",
        "missing AIDE": "Assert second converge preserves active AIDE baseline",
    }
    checks = []
    for scenario_id, (name, overrides) in zip(scenario_ids, cases, strict=True):
        checks.append({"ansible.builtin.set_fact": copy.deepcopy({**variables, **overrides})})
        checks.extend(
            expected_outcome(
                f"{scenario_id} ({name})",
                copy.deepcopy(tasks),
                error=None if name == "valid" else "Assertion failed",
                failed_task=failed_tasks.get(name),
            )
        )
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        baseline = directory / "aide.sha256"
        baseline.write_text("a" * 64)
        playbook = directory / "assert.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "gather_facts": False,
                        "tasks": checks,
                    }
                ]
            )
        )
        result = run_ansible(directory, playbook, {"COMPAT_AIDE_BASELINE": str(baseline)})
        details = result.stdout + result.stderr
        assert result.returncode == 0, details
        assert re.search(r"rescued=6\s", details), details
        for scenario_id, (name, _) in zip(scenario_ids, cases, strict=True):
            assert f"TASK [Require outcome: {scenario_id} ({name})]" in details, details
