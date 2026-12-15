"""Execute native sudo validation tasks locally, substituting only the converter process."""

import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

from ansible_helpers import COMPAT, expected_outcome, run_ansible

TASKS = COMPAT / "tasks/verify/sudo.yml"
POLICY = {"use_pty": True, "env_reset": True, "timestamp_timeout": "15"}
ARGV = ["/usr/bin/cvtsudoers", "-c", "/dev/null", "-f", "json", "-s", "aliases,privileges", "/etc/sudoers"]


def document(options=None):
    return {
        "Defaults": [{"Options": [{key: value} for key, value in (POLICY if options is None else options).items()]}]
    }


def run_fixtures(fixtures):
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        tasks = yaml.safe_load(TASKS.read_text())
        converter = directory / "cvtsudoers"
        log = directory / "calls.jsonl"
        converter.write_text(
            f"#!{sys.executable}\n"
            "import json, os, pathlib, sys\n"
            f"with pathlib.Path({str(log)!r}).open('a') as stream:\n"
            "    stream.write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "sys.stdout.write(pathlib.Path(os.environ['SUDO_OUTPUT']).read_text())\n"
            "sys.stderr.write('converter diagnostic\\n' if os.environ['SUDO_RC'] != '0' else '')\n"
            "sys.exit(int(os.environ['SUDO_RC']))\n"
        )
        converter.chmod(0o700)
        plays = [{"name": "Initialize fixture count", "ansible.builtin.set_fact": {"sudo_fixture_count": 0}}]
        snapshots = {}
        for index, fixture in enumerate(fixtures):
            output, valid, diagnostic, status = fixture
            source = directory / f"output-{index}.json"
            source.write_text(output if isinstance(output, str) else json.dumps(output))
            snapshots[source] = source.read_bytes()
            shared = copy.deepcopy(tasks)
            shared[0]["ansible.builtin.command"]["argv"][0] = str(
                directory / "missing-cvtsudoers" if status is None else converter
            )
            include = directory / f"verify-{index}.yml"
            include.write_text(yaml.safe_dump(shared))
            plays.extend(
                expected_outcome(
                    f"Exercise fixture {index}",
                    [{"name": "Execute actual sudo tasks", "ansible.builtin.include_tasks": str(include)}],
                    error=None if valid else diagnostic,
                    environment={"SUDO_OUTPUT": str(source), "SUDO_RC": str(status or 0)},
                )
            )
            plays.append(
                {
                    "name": "Count exercised fixtures",
                    "ansible.builtin.set_fact": {"sudo_fixture_count": "{{ sudo_fixture_count + 1 }}"},
                }
            )
        plays.append(
            {
                "name": "Require all fixtures executed",
                "ansible.builtin.assert": {"that": f"sudo_fixture_count == {len(fixtures)}"},
            }
        )
        playbook = directory / "check.yml"
        playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": plays}]))
        completed = run_ansible(directory, playbook)
        details = completed.stdout + completed.stderr
        assert completed.returncode == 0, details
        assert re.search(r"changed=0\s+unreachable=0\s+failed=0", details), details
        assert re.search(rf"rescued={sum(not fixture[1] for fixture in fixtures)}\s", details), details
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        assert calls == [ARGV[1:]] * sum(fixture[3] is not None for fixture in fixtures)
        for source, original in snapshots.items():
            assert source.read_bytes() == original


def test_read_only_native_command_contract():
    tasks = yaml.safe_load(TASKS.read_text())
    command = tasks[0]
    assert command["ansible.builtin.command"] == {"argv": ARGV, "expand_argument_vars": False}
    assert command["timeout"] == 300
    assert command["changed_when"] is False
    assert "failed_when" not in command
    for task in tasks:
        modules = [key for key in task if key.startswith("ansible.builtin.")]
        assert len(modules) == 1
        assert modules[0] in {"ansible.builtin.command", "ansible.builtin.assert", "ansible.builtin.set_fact"}
    assert sum("ansible.builtin.command" in task for task in tasks) == 1


def test_options_are_validated_once_without_accumulating_facts():
    tasks = yaml.safe_load(TASKS.read_text())
    facts = [task for task in tasks if "ansible.builtin.set_fact" in task]
    assert len(facts) == 1
    assert "loop" not in facts[0]
    assert set(facts[0]["ansible.builtin.set_fact"]) == {"compat_sudo_document"}
    assert sum("subelements('Options')" in task.get("loop", "") for task in tasks) == 1


@pytest.mark.ansible
def test_valid_globals_unrelated_scopes_and_repeated_invocation():
    scoped = document()
    scoped["Defaults"].extend(
        [
            {"Binding": [], "Options": [{"env_keep": "use_pty env_reset timestamp_timeout=0"}]},
            {
                "Binding": [{"username": "admin"}],
                "Options": [{"operation": "list_add", "env_keep": ["timestamp_timeout=0", "A#B"]}],
            },
            {"Options": [{"use_pty": True}]},
        ]
    )
    split = {"Defaults": [{"Options": [{key: value}]} for key, value in POLICY.items()]}
    run_fixtures(
        [
            (document(), True, "", 0),
            (scoped, True, "", 0),
            (split, True, "", 0),
            ({}, False, "Missing sudo hardening Defaults", 0),
            (document(), True, "", 0),
        ]
    )


@pytest.mark.ansible
def test_malformed_json_shapes_and_converter_failures():
    fixtures = [(raw, False, "from_json", 0) for raw in ("", "not JSON", '{"Defaults":')]
    fixtures.extend((value, False, "Invalid sudo policy JSON", 0) for value in ([], None, True, 1, '"text"'))
    fixtures.extend(
        ({"Defaults": value}, False, "Invalid sudo Defaults array", 0) for value in ({}, None, "text", True, 1)
    )
    fixtures.extend(
        ({"Defaults": [entry]}, False, "Invalid sudo Defaults entry", 0)
        for entry in (None, [], True, 1, "text", {}, {"Options": None}, {"Options": {}}, {"Options": "text"})
    )
    fixtures.extend(
        ({"Defaults": [{"Options": [option]}]}, False, "Invalid sudo Defaults option", 0)
        for option in (None, [], True, 1, "text")
    )
    fixtures.extend(
        [
            (document(), False, "converter diagnostic", 1),
            (document(), False, "Error executing command", None),
        ]
    )
    run_fixtures(fixtures)


@pytest.mark.ansible
def test_reject_missing_settings_and_empty_defaults():
    fixtures = [({}, False, "Missing sudo hardening Defaults", 0)]
    fixtures.extend(
        ({"Defaults": defaults}, False, "Missing sudo hardening Defaults", 0)
        for defaults in ([], [{"Options": []}], [{"Options": [{}]}])
    )
    for name in POLICY:
        options = {key: value for key, value in POLICY.items() if key != name}
        fixtures.append((document(options), False, "Missing sudo hardening Defaults", 0))
    run_fixtures(fixtures)


@pytest.mark.ansible
def test_reject_wrong_types_and_superseded_conflicts():
    fixtures = []
    for name, expected in POLICY.items():
        values = (
            (False, 1, 1.0, "true", None, [], {})
            if name != "timestamp_timeout"
            else (15, True, 15.0, "015", "0", None, [], {})
        )
        for value in values:
            # A later correct assignment must never hide an earlier conflict.
            invalid = document()
            invalid["Defaults"].insert(0, {"Options": [{name: value}]})
            fixtures.append((invalid, False, "Conflicting or scoped sudo", 0))
        extra = document()
        extra["Defaults"].append({"Options": [{name: expected, "operation": "list_add"}]})
        fixtures.append((extra, False, "Conflicting or scoped sudo", 0))
        later = document()
        later["Defaults"].append({"Options": [{name: False}]})
        fixtures.append((later, False, "Conflicting or scoped sudo", 0))
    run_fixtures(fixtures)


@pytest.mark.ansible
def test_real_converter_includes_continuations_and_policy_rejections():
    binary = shutil.which("cvtsudoers")
    if not binary:
        pytest.skip("cvtsudoers unavailable; native-task JSON and converter-failure fixtures still run")
    fixtures = []
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        included = directory / "include dir"
        included.mkdir()
        options = included / "policy"
        sudoers = directory / "sudoers"
        for directive in ("@include", "#include", "@includedir", "#includedir"):
            target = included if directive.endswith("dir") else options
            sudoers.write_text(f'{directive} "{target}" # included policy\n')
            for override in ("", "Defaults !use_pty\n", "Defaults:admin env_reset\n", "invalid sudoers\n"):
                options.write_text(
                    'Defaults\tuse_pty, \\\n env_reset, timestamp_timeout="15"\n'
                    'Defaults env_keep += "timestamp_timeout=0 A#B"\n' + override
                )
                completed = subprocess.run(  # noqa: S603 -- Parse only disposable sudoers fixtures.
                    [binary, *ARGV[1:-1], str(sudoers)],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=30,
                )
                valid = not override
                if valid:
                    assert completed.returncode == 0, completed.stderr
                diagnostic = "converter diagnostic" if completed.returncode else "Conflicting or scoped sudo"
                fixtures.append((completed.stdout, valid, diagnostic if not valid else "", completed.returncode))
    run_fixtures(fixtures)


@pytest.mark.ansible
def test_reject_every_protected_scope_even_empty_binding():
    fixtures = []
    for binding in ([], {}, None, "", [{"username": "admin"}], [{"hostname": "ALL"}], [{"command": "/bin/sh"}]):
        for name, value in POLICY.items():
            scoped = document()
            scoped["Defaults"].append({"Binding": binding, "Options": [{name: value}]})
            fixtures.append((scoped, False, "Conflicting or scoped sudo", 0))
    run_fixtures(fixtures)
