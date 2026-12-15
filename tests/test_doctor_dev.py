"""Contributor diagnostics regressions; all executable probes are mocked."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from doctor_helpers import doctor, invoke


@pytest.fixture
def dev(tmp_path, monkeypatch):
    pin = f"{sys.version_info.major}.{sys.version_info.minor}"
    (tmp_path / ".python-version").write_text(pin)
    (tmp_path / "pyproject.toml").write_text('[project]\nrequires-python = ">=3,<4"\n')
    (tmp_path / "mise.toml").write_text('[settings]\nlockfile_platforms = ["linux-x64"]\n[tools]\nnode = "26.15.0"\n')
    (tmp_path / "mise.lock").write_text(
        '[[tools.node]]\nversion = "26.15.0"\n[tools.node."platforms.linux-x64"]\n'
        'url = "https://corporate.example/node.tar.gz"\nchecksum = "sha256:example"\n'
    )
    hook = tmp_path / "hooks/pre-commit"
    hook.parent.mkdir()
    hook.write_text("#!/bin/sh\nexec prek hook-impl\n")
    hook.chmod(0o755)
    monkeypatch.setattr(doctor, "ROOT", tmp_path)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(doctor, "load_helpers", Mock(side_effect=AssertionError("VM helpers forbidden")))

    def run(command, **kwargs):
        assert kwargs == {
            "cwd": tmp_path,
            "timeout": 5,
            "stdin": subprocess.DEVNULL,
            "capture_output": True,
            "text": True,
            "check": False,
        }
        if command == ["/bin/java", "-version"]:
            return subprocess.CompletedProcess(command, 0, "", "Java runtime")
        assert command[:3] == ["/bin/git", "--no-pager", "--no-optional-locks"]

        assert command[3:] == ["rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-commit"]
        return subprocess.CompletedProcess(command, 0, str(hook) + "\n", "")

    runner = Mock(side_effect=run)
    monkeypatch.setattr(doctor.subprocess, "run", runner)
    return tmp_path, hook, runner


def test_dev_passes_without_vm_or_writes(dev, monkeypatch):
    for name in ("write_text", "write_bytes", "mkdir", "unlink", "touch"):
        monkeypatch.setattr(Path, name, Mock(side_effect=AssertionError("Writes forbidden")))
    status, output = invoke("--scope", "dev")
    assert status == 0, output
    assert "0 failed (dev)" in output
    assert "mirrors accepted" in output
    assert "no installs, sync, guests or repairs" in output
    assert len(dev[2].call_args_list) == 2
    doctor.load_helpers.assert_not_called()


@pytest.mark.parametrize("tool", ["git", "java", "jing", "node", "mise", "prek", "uv", "ruff"])
@pytest.mark.usefixtures("dev")
def test_missing_contributor_tools_fail(monkeypatch, tool):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None if name == tool else f"/bin/{name}")
    status, output = invoke("--scope", "dev")
    assert status == 1
    assert f"FAIL: {tool}:" in output


@pytest.mark.parametrize("mode", ["missing", "nonexecutable", "unrelated"])
def test_missing_or_unusable_hook(dev, mode):
    hook = dev[1]
    if mode == "missing":
        hook.unlink()
    elif mode == "nonexecutable":
        hook.chmod(0o644)
    else:
        hook.write_text("#!/bin/sh\nexit 0\n")
    status, output = invoke("--scope", "dev")
    assert status == 1
    assert "FAIL: Contributor pre-commit hook:" in output


@pytest.mark.parametrize("location", ["custom-hooks", "common.git/hooks"])
def test_git_resolved_hook_location_is_used(dev, location):
    root, hook, runner = dev
    hook.unlink()
    resolved = root / location / "pre-commit"
    resolved.parent.mkdir(parents=True)
    resolved.write_text("#!/bin/sh\n# pre_commit hook\n")
    resolved.chmod(0o755)
    runner.side_effect = [
        subprocess.CompletedProcess([], 0, str(resolved), ""),
        subprocess.CompletedProcess([], 0, "", ""),
    ]
    status, output = invoke("--scope", "dev")
    assert status == 0, output
    assert str(resolved) in output
    assert runner.call_args_list[0].args[0][3:] == [
        "rev-parse",
        "--path-format=absolute",
        "--git-path",
        "hooks/pre-commit",
    ]


@pytest.mark.parametrize("tool", ["git", "java"])
@pytest.mark.parametrize("failure", ["timeout", "oserror", "nonzero"])
def test_probe_errors_are_reported_independently(dev, tool, failure):
    runner = dev[2]
    original = runner.side_effect

    def run(command, **kwargs):
        if command[0] != f"/bin/{tool}":
            return original(command, **kwargs)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, 5)
        if failure == "oserror":
            message = "cannot execute"
            raise OSError(message)
        return subprocess.CompletedProcess(command, 1, "", "failed")

    runner.side_effect = run
    status, output = invoke("--scope", "dev")
    assert status == 1
    assert "Summary:" in output
    if tool == "git":
        diagnostic = "Cannot resolve pre-commit hook" if failure == "nonzero" else "Cannot inspect Git hooks"
        assert f"FAIL: {diagnostic}" in output
        assert "PASS: Java runtime:" in output
    else:
        diagnostic = "Java runtime:" if failure == "nonzero" else "Cannot query Java runtime"
        assert f"FAIL: {diagnostic}" in output
        assert "PASS: Contributor pre-commit hook:" in output


@pytest.mark.parametrize("filename", ["mise.lock", "mise.toml", "pyproject.toml", ".python-version"])
def test_missing_configuration_is_actionable(dev, filename):
    (dev[0] / filename).unlink()
    status, output = invoke("--scope", "dev")
    assert status == 1
    assert "Cannot inspect" in output


@pytest.mark.parametrize(
    ("pin", "requirement", "expected"),
    [
        ("3.15", ">=3.15,<4", True),
        ("3.14", ">=3.15,<4", False),
        ("4.0", ">=3.15,<4", False),
        ("3.15.1", ">3.15,<=3.16", True),
        ("3.15", "~=3.15", False),
        ("latest", ">=3", False),
    ],
    ids=["compatible", "too-old", "too-new", "patch", "unsupported-specifier", "non-numeric"],
)
def test_python_pin_comparison(pin, requirement, expected):
    assert doctor.python_compatible(pin, requirement) is expected


def test_running_python_mismatch(dev):
    (dev[0] / ".python-version").write_text("3.99")
    status, output = invoke("--scope", "dev")
    assert status == 1
    assert "FAIL: Running Python" in output


@pytest.mark.parametrize("field", ["url", "checksum", "version"])
def test_incomplete_or_mismatched_lock(dev, field):
    lock = dev[0] / "mise.lock"
    lock.write_text("\n".join(line for line in lock.read_text().splitlines() if not line.startswith(field)))
    status, output = invoke("--scope", "dev")
    assert status == 1
    assert "FAIL: Lock metadata node" in output


def test_repository_lock_includes_node_mirror_for_all_supported_platforms():
    config = doctor.read_toml("mise.toml")
    lock = doctor.read_toml("mise.lock")
    results = []
    doctor.check_lock_metadata(config, lock, lambda ok, message: results.append((ok, message)))
    assert results
    assert all(ok for ok, _message in results)
    node = [message for _ok, message in results if "metadata node " in message]
    assert len(node) == 3
    assert not any("lima" in message and "linux" in message for _ok, message in results)
    assert not any("qemu" in message and "macos" in message for _ok, message in results)


def test_git_hook_read_permission_failure(dev, monkeypatch):
    original = Path.open

    def open_path(path, *args, **kwargs):
        if path == dev[1]:
            message = "hook unreadable"
            raise PermissionError(message)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_path)
    assert invoke("--scope", "dev")[0] == 1
