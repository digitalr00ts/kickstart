"""Exercise contributor task dispatch with command shims, without builds or guests."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PYTHON_CHECK = ["uv", "run", "--group", "test", "--frozen", "python", "-m", "pytest", "tests"]
WORKFLOW_CHECK = [*PYTHON_CHECK[:-1], ".github/workflows"]
FAST_PYTHON_CHECK = [*PYTHON_CHECK, "-m", "not ansible"]
ANSIBLE_CHECK = [*PYTHON_CHECK, "-m", "ansible"]
ARTIFACT_CHECK = ["node", "--test", "tests/test_artifact_cleanup.cjs", "tests/test_select_artifact.cjs"]
FAST_CHECK_CALLS = [FAST_PYTHON_CHECK, ARTIFACT_CHECK, WORKFLOW_CHECK]
CHECK_CALLS = [*FAST_CHECK_CALLS, ANSIBLE_CHECK]


@pytest.fixture
def task_env(tmp_path):
    directory = tmp_path / "mise task tests"
    directory.mkdir()
    shutil.copyfile(ROOT / "mise.toml", directory / "mise.toml")
    with (directory / "mise.toml").open("rb") as config:
        tools = tomllib.load(config)["tools"]
    log = directory / "calls.jsonl"
    bin_directory = directory / "bin"
    bin_directory.mkdir()
    recorder = directory / "record.py"
    recorder.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "call = [Path(sys.argv[1]).name, *sys.argv[2:]]\n"
        "with Path(os.environ['TASK_LOG']).open('a') as log:\n"
        "    log.write(json.dumps(call) + '\\n')\n"
        "sys.exit(23 if call == json.loads(os.environ.get('FAIL_CALL', 'null')) else 0)\n",
        encoding="utf-8",
    )
    for name in ("uv", "node", "prek", "bash", "limactl"):
        shim = bin_directory / name
        shim.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(recorder))} "$0" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
    # Ignore inherited mise settings and tools, even when launched via `mise run check:python`.
    env = {key: value for key, value in os.environ.items() if not key.startswith("MISE_")}
    global_config = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "mise"
    env.update(
        {
            "HOME": str(directory / "home"),
            "XDG_CONFIG_HOME": str(directory / "config"),
            "PATH": os.pathsep.join((str(bin_directory), "/usr/bin", "/bin")),
            "MISE_CONFIG_DIR": str(directory / "config" / "mise"),
            "MISE_DATA_DIR": str(directory / "data"),
            "MISE_CACHE_DIR": str(directory / "cache"),
            "MISE_STATE_DIR": str(directory / "state"),
            "MISE_IGNORED_CONFIG_PATHS": os.pathsep.join(
                (
                    str(global_config),
                    str(Path.home() / ".config" / "mise"),
                    os.environ.get("MISE_GLOBAL_CONFIG_FILE", str(global_config / "config.toml")),
                )
            ),
            "MISE_TRUSTED_CONFIG_PATHS": str(directory),
            "MISE_AUTO_INSTALL": "false",
            "MISE_DISABLE_TOOLS": ",".join(tools),
            "MISE_OFFLINE": "true",
            "MISE_TASK_SHELL": "/bin/sh -c",
            "TASK_LOG": str(log),
        }
    )
    env.pop("FAIL_CALL", None)
    env.pop("LIMA_INSTANCE", None)
    return env


@pytest.fixture
def dispatch(task_env):
    mise = shutil.which("mise")
    if mise is None:
        pytest.skip("mise executable is not installed")
    log = Path(task_env["TASK_LOG"])

    def run(task, *args, fail_call=None):
        log.unlink(missing_ok=True)
        env = task_env.copy()
        if fail_call is not None:
            env["FAIL_CALL"] = json.dumps(fail_call)
        result = subprocess.run(  # noqa: S603 -- Resolve installed mise; dispatch only controlled tasks and test shims.
            [mise, "run", task, "--", *args],
            cwd=log.parent,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
        return result, calls

    return run


@pytest.mark.parametrize("scope", [pytest.param("test", id="test"), pytest.param("scope with spaces", id="spaces")])
def test_doctor_forwards_arguments_without_sync(dispatch, scope):
    # The shim checks forwarding, not doctor's validation of scope values.
    result, calls = dispatch("doctor", "--scope", scope)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [["uv", "run", "--no-project", "python", "scripts/doctor.py", "--scope", scope]]


def test_build_forwards_version_and_architecture(dispatch):
    result, calls = dispatch("build", "45", "aarch64")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [["bash", "scripts/build.sh", "45", "aarch64"]]


@pytest.mark.parametrize(
    ("task", "group"),
    [
        pytest.param("setup:dev", "test", id="setup"),
        pytest.param("test", "test", id="base"),
        pytest.param("test:compat", "test", id="compat"),
        pytest.param("check:python", "test", id="python"),
        pytest.param("check:python:fast", "test", id="fast-python"),
        pytest.param("check:ansible", "test", id="ansible-integration"),
        pytest.param("check:workflows", "test", id="workflows"),
        pytest.param("check:kiwi", "build", id="kiwi"),
        pytest.param("lint:ansible", "lint", id="ansible"),
        pytest.param("docs:build", "docs", id="docs-build"),
        pytest.param("docs:serve", "docs", id="docs-serve"),
    ],
)
def test_project_uv_tasks_use_frozen_dependency_groups(dispatch, task, group):
    result, calls = dispatch(task)
    assert result.returncode == 0, result.stdout + result.stderr
    uv_calls = [call for call in calls if call[0] == "uv"]
    assert uv_calls, calls
    for call in uv_calls:
        assert "--frozen" in call
        assert "--group" in call
        assert call[call.index("--group") + 1] == group


@pytest.mark.parametrize(
    ("task", "command"),
    [
        pytest.param("test:compat", ["python", "scripts/test-compat.py"], id="compat"),
        pytest.param("test", ["molecule", "test", "-s", "qemu"], id="base"),
    ],
)
def test_compatibility_is_explicit_and_separate_from_base_tests(dispatch, task, command):
    result, calls = dispatch(task)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [["uv", "run", "--group", "test", "--frozen", *command]]


def test_check_kiwi_validates_both_releases_and_profiles(dispatch):
    result, calls = dispatch("check:kiwi")
    assert result.returncode == 0, result.stdout + result.stderr
    coverage = []
    for call in calls:
        assert "kiwi-ng" in call
        assert "--kiwi-file" in call
        assert "--profile" in call
        coverage.append((call[call.index("--kiwi-file") + 1], call[call.index("--profile") + 1]))
    assert sorted(coverage) == [
        (f"fedora-{version}.kiwi", profile) for version in ("44", "45") for profile in ("aarch64", "x86_64")
    ]


@pytest.mark.parametrize("fail_sync", [pytest.param(False, id="success"), pytest.param(True, id="sync-failure")])
def test_dev_setup_does_not_install_hooks_when_sync_fails(dispatch, fail_sync):
    sync = ["uv", "sync", "--group", "test", "--frozen"]
    result, calls = dispatch("setup:dev", fail_call=sync if fail_sync else None)
    if fail_sync:
        assert result.returncode != 0, result.stdout + result.stderr
        assert calls == [sync]
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert calls == [sync, ["prek", "install"]]


def test_ansible_lint_forwards_options(dispatch):
    options = ["-v", "--force-color", "--fix"]
    result, calls = dispatch("lint:ansible", *options)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(calls) == 1
    assert "ansible-lint" in calls[0]
    assert calls[0][-len(options) :] == options


@pytest.mark.parametrize("task", [pytest.param("docs:build", id="build"), pytest.param("docs:serve", id="serve")])
def test_docs_build_is_strict_and_preview_is_loopback_only(dispatch, task):
    result, calls = dispatch(task)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(calls) == 1
    call = calls[0]
    assert "zensical" in call
    if task == "docs:build":
        assert "build" in call
        assert "--strict" in call
    else:
        assert "serve" in call
        assert "--dev-addr" in call
        assert call[call.index("--dev-addr") + 1] == "127.0.0.1:8000"


@pytest.mark.parametrize(
    "instance", [pytest.param("kiwi-builder", id="default"), pytest.param("builder with spaces", id="environment")]
)
def test_lima_create_preserves_default_and_environment_instance(dispatch, task_env, instance):
    if instance != "kiwi-builder":
        task_env["LIMA_INSTANCE"] = instance
    command = ["limactl", "start", "--tty=false", "--name", instance, "lima/kiwi-builder.yaml"]
    result, calls = dispatch("lima:create")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [command]


@pytest.mark.parametrize(
    ("args", "instance_env", "expected"),
    [
        pytest.param([], None, ["stop", "kiwi-builder"], id="defaults"),
        pytest.param(["start"], None, ["start", "kiwi-builder"], id="command"),
        pytest.param(["stop"], "builder with spaces", ["stop", "builder with spaces"], id="environment"),
        pytest.param(
            ["start", "explicit builder"], "ignored builder", ["start", "explicit builder"], id="explicit-precedence"
        ),
    ],
)
def test_lima_preserves_defaults_arguments_and_environment_precedence(dispatch, task_env, args, instance_env, expected):
    if instance_env is not None:
        task_env["LIMA_INSTANCE"] = instance_env
    result, calls = dispatch("lima", *args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [["limactl", *expected]]


@pytest.mark.parametrize(
    ("task", "expected"),
    [
        pytest.param("check:python", PYTHON_CHECK, id="python"),
        pytest.param("check:python:fast", FAST_PYTHON_CHECK, id="fast-python"),
        pytest.param("check:ansible", ANSIBLE_CHECK, id="ansible-integration"),
        pytest.param("check:workflows", WORKFLOW_CHECK, id="workflows"),
    ],
)
def test_python_checks_use_separate_pytest_locations(dispatch, task, expected):
    result, calls = dispatch(task)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [expected]


@pytest.mark.parametrize(
    ("task", "expected"),
    [pytest.param("check:fast", FAST_CHECK_CALLS, id="fast"), pytest.param("check", CHECK_CALLS, id="comprehensive")],
)
def test_aggregate_check_runs_suites_sequentially(dispatch, task, expected):
    result, calls = dispatch(task)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == expected


@pytest.mark.parametrize(
    ("task", "expected", "failure_index"),
    [
        pytest.param("check:fast", FAST_CHECK_CALLS, 0, id="fast-python"),
        pytest.param("check:fast", FAST_CHECK_CALLS, 1, id="fast-artifacts"),
        pytest.param("check:fast", FAST_CHECK_CALLS, 2, id="fast-workflows"),
        pytest.param("check", CHECK_CALLS, 0, id="comprehensive-python"),
        pytest.param("check", CHECK_CALLS, 1, id="comprehensive-artifacts"),
        pytest.param("check", CHECK_CALLS, 2, id="comprehensive-workflows"),
        pytest.param("check", CHECK_CALLS, 3, id="comprehensive-ansible"),
    ],
)
def test_aggregate_check_stops_at_failed_suite(dispatch, task, expected, failure_index):
    result, calls = dispatch(task, fail_call=expected[failure_index])
    assert result.returncode != 0, result.stdout + result.stderr
    assert calls == expected[: failure_index + 1]
