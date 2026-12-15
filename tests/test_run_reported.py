"""Base workflow evidence regressions without booting or destroying guests."""

import importlib.util
import json
import os
import signal
import sys
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with pytest.MonkeyPatch.context() as patch:
    patch.syspath_prepend(str(SCRIPTS))
    SPEC = importlib.util.spec_from_file_location("run_reported", SCRIPTS / "run-reported.py")
    runner = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(runner)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner.results, "source_identity", lambda _: {"commit": None, "dirty": None})
    monkeypatch.setattr(runner.results.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(runner.results.subprocess, "Popen", Mock(side_effect=AssertionError("Unexpected child")))
    monkeypatch.delenv("MOLECULE_EPHEMERAL_DIRECTORY", raising=False)
    monkeypatch.delenv("IMAGE_PATH", raising=False)
    return tmp_path


def report(root):
    paths = list((root / "output/reports").glob("*/result.json"))
    assert len(paths) == 1
    return paths[0], json.loads(paths[0].read_text())


@pytest.mark.parametrize("status", [0, 27], ids=["passed", "failed"])
def test_unchanged_command_no_second_destroy_and_allowlisted_logs(checkout, monkeypatch, status):
    calls = []
    image = checkout / "source.qcow2"
    image.write_text("unchanged")
    monkeypatch.setenv("IMAGE_PATH", str(image))
    monkeypatch.setenv("PRIVATE_TOKEN", "not-for-report")
    inherited_logs = checkout / "original-logs"
    monkeypatch.setenv("VM_LOG_DIR", str(inherited_logs))

    def command(argv, root, env, evidence):
        calls.append((argv, root))
        logs = Path(env["VM_LOG_DIR"])
        assert logs != inherited_logs
        assert logs.parent.parent == checkout / "output/reports"
        logs.mkdir()
        (logs / "console.log").write_text("console")
        (logs / "supervisor.log").write_text("supervisor")
        (logs / "key").write_text("not-for-report")
        initial = json.loads((logs.parent / "result.json").read_text())
        assert initial["phase"] == "molecule_test_command"
        assert initial["exit_code"] is None
        evidence["child_exit_code"] = status
        return status

    monkeypatch.setattr(runner.results, "command", command)
    assert runner.main([]) == status
    path, data = report(checkout)
    assert calls == [(["molecule", "test", "-s", "qemu"], checkout)]
    assert data["cleanup"] == "unknown"
    assert data["architecture"] == "aarch64"
    assert data["fedora_release"] is None
    assert data["child_exit_code"] == status
    assert data["failure_phase"] == ("molecule_test_command" if status else None)
    assert {Path(log).name for log in data["logs"]} == {"console.log", "supervisor.log"}
    assert "not-for-report" not in path.read_text()
    assert image.read_text() == "unchanged"


@pytest.mark.parametrize("failure", [OSError("secret-key"), KeyboardInterrupt()], ids=["os", "interrupt"])
def test_failures_are_sanitized_and_persisted(checkout, monkeypatch, failure):
    monkeypatch.setattr(runner.results, "command", Mock(side_effect=failure))
    expected = 130 if isinstance(failure, KeyboardInterrupt) else 1
    assert runner.main([]) == expected
    path, data = report(checkout)
    assert data["exit_code"] == expected
    assert data["cleanup"] == "unknown"
    assert "secret-key" not in path.read_text()
    assert data["logs"] == []


def test_only_safe_explicit_pointer_is_discovered(checkout, monkeypatch):
    home = checkout / "home"
    home.mkdir()
    state = home / ".molecule-vm-retained"
    state.mkdir(mode=0o700)
    (state / "key").write_text("private")
    ephemeral = checkout / "ephemeral"
    ephemeral.mkdir()
    pointer = ephemeral / "vm-state"
    pointer.write_text(str(state))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("MOLECULE_EPHEMERAL_DIRECTORY", str(ephemeral))
    monkeypatch.setattr(runner.results, "command", lambda *_: 1)
    assert runner.main([]) == 1
    _, data = report(checkout)
    assert data["retained_state"] == [{"pointer": str(pointer), "directory": str(state)}]
    assert (state / "key").read_text() == "private"
    pointer.unlink()
    pointer.symlink_to(state / "key")
    assert runner.results.retained_pointer(dict(os.environ)) == []
    assert runner.results.retained_pointer({}) == []


@pytest.mark.parametrize("delivery", ["spawn", "after-spawn", "wait"])
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM], ids=["sigint", "sigterm"])
def test_interrupt_forwarded_once_and_child_waited(checkout, monkeypatch, signum, delivery):
    evidence = runner.results.new_report("base_test", {})
    handlers = {}
    restored = []

    def register(sig, handler):
        if callable(handler):
            handlers[sig] = handler
        else:
            restored.append(sig)
        return signal.SIG_DFL

    child = Mock(pid=9876)

    def wait():
        handlers[signum](signum, None)
        handlers[signum](signum, None)
        return 0

    child.wait.side_effect = wait

    def spawn(*_args, **_kwargs):
        if delivery == "spawn":
            handlers[signum](signum, None)
        return child

    popen = Mock(side_effect=spawn)
    killpg = Mock()
    monkeypatch.setattr(runner.results.signal, "signal", register)
    monkeypatch.setattr(runner.results.subprocess, "Popen", popen)
    monkeypatch.setattr(runner.results.os, "killpg", killpg)
    injected = False

    def inject_after_spawn(frame, _event, _arg):
        nonlocal injected
        if frame.f_code is runner.results.command.__code__ and frame.f_locals.get("process") is child and not injected:
            injected = True
            handlers[signum](signum, None)
        return inject_after_spawn

    previous_trace = sys.gettrace()
    try:
        if delivery == "after-spawn":
            sys.settrace(inject_after_spawn)
        assert runner.results.command(["molecule", "test", "-s", "qemu"], checkout, {}, evidence) == 128 + signum
    finally:
        sys.settrace(previous_trace)
    assert injected == (delivery == "after-spawn")
    child.send_signal.assert_called_once_with(signum)
    killpg.assert_not_called()
    child.wait.assert_called_once_with()
    assert evidence["child_exit_code"] == 0
    assert evidence["interrupted_signal"] == signum
    assert set(restored) == {signal.SIGINT, signal.SIGTERM}
    assert popen.call_args.kwargs["start_new_session"] is False
    child.kill.assert_not_called()
    child.terminate.assert_not_called()


def test_child_signal_exit_is_shell_compatible(checkout, monkeypatch):
    child = Mock()
    child.wait.return_value = -signal.SIGTERM
    monkeypatch.setattr(runner.results.subprocess, "Popen", Mock(return_value=child))
    evidence = runner.results.new_report("base_test", {})
    assert runner.results.command(["molecule"], checkout, {}, evidence) == 143
    assert evidence["child_exit_code"] == -signal.SIGTERM


@pytest.mark.parametrize("status", [0, 23], ids=["success", "failure"])
@pytest.mark.usefixtures("checkout")
def test_report_failure_retains_child_exit(monkeypatch, status):
    monkeypatch.setattr(runner.results, "command", lambda *_: status)
    original = runner.results.write_report

    def write(directory, evidence):
        if evidence["exit_code"] is not None:
            message = "private"
            raise OSError(message)
        original(directory, evidence)

    monkeypatch.setattr(runner.results, "write_report", write)
    assert runner.main([]) == (status or 1)


@pytest.mark.usefixtures("checkout")
def test_report_failure_prevents_test_launch(monkeypatch):
    command = Mock()
    monkeypatch.setattr(runner.results, "command", command)
    monkeypatch.setattr(runner.results, "write_report", Mock(side_effect=OSError("private")))
    assert runner.main([]) == 1
    command.assert_not_called()


def test_log_symlinks_are_not_advertised(checkout, monkeypatch):
    def command(_argv, _root, env, _evidence):
        logs = Path(env["VM_LOG_DIR"])
        logs.mkdir()
        (logs / "console.log").symlink_to(checkout / "private")
        return 0

    (checkout / "private").write_text("private-key")
    monkeypatch.setattr(runner.results, "command", command)
    assert runner.main([]) == 0
    _, data = report(checkout)
    assert data["logs"] == []


def test_reporting_task_is_opt_in_and_base_task_stays_unchanged():
    with (SCRIPTS.parent / "mise.toml").open("rb") as stream:
        tasks = tomllib.load(stream)["tasks"]
    assert tasks["test"]["run"] == "uv run --group test --frozen molecule test -s qemu"
    assert tasks["test:report"]["run"] == "uv run --group test --frozen python scripts/run-reported.py"
    assert "depends" not in tasks["test"]
    assert "depends_post" not in tasks["test"]
