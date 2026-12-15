"""Named build regressions without invoking builders or privileged tools."""

import importlib.util
import json
import os
import shlex
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with pytest.MonkeyPatch.context() as patch:
    patch.syspath_prepend(str(SCRIPTS))
    SPEC = importlib.util.spec_from_file_location("build_named", SCRIPTS / "build-named.py")
    build = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(build)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "checkout with spaces"
    (root / "kiwi").mkdir(parents=True)
    (root / "kiwi/fedora-45.kiwi").touch()
    monkeypatch.setattr(build, "ROOT", root)
    monkeypatch.setattr(build.results, "source_identity", lambda _: {"commit": "a" * 40, "dirty": True})
    monkeypatch.setattr(build.results.platform, "system", lambda: "Linux")
    monkeypatch.setattr(build.results.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(build.results.subprocess, "Popen", Mock(side_effect=AssertionError("Unexpected child")))
    return root


def report(root):
    paths = list((root / "output/runs").glob("*/result.json"))
    assert len(paths) == 1
    return paths[0], json.loads(paths[0].read_text())


def test_success_unique_output_and_exact_quoted_handoff(checkout, monkeypatch, capsys):
    calls = []

    def command(argv, root, env, evidence):
        calls.append((argv, root, env))
        initial = json.loads((Path(env["OUTPUT_DIR"]) / "result.json").read_text())
        assert initial["phase"] == "build_command"
        assert initial["exit_code"] is None
        output = Path(env["OUTPUT_DIR"]) / "x86_64"
        output.mkdir()
        (output / "image name.qcow2").touch()
        evidence["child_exit_code"] = 0
        return 0

    monkeypatch.setattr(build.results, "command", command)
    monkeypatch.setenv("OUTPUT_DIR", "/do-not-use")
    assert build.main([]) == 0
    path, data = report(checkout)
    image = path.parent / "x86_64/image name.qcow2"
    assert path.parent.name.startswith("fedora-45-aaaaaaaaaaaa-")
    assert calls[0][0] == ["bash", "scripts/build.sh", "45", "x86_64"]
    assert calls[0][1] == checkout
    assert calls[0][2]["OUTPUT_DIR"] == str(path.parent)
    assert f"IMAGE_PATH={shlex.quote(str(image))} mise run test" in capsys.readouterr().out
    assert data["image"]["path"] == str(image)
    assert data["source"] == {"commit": "a" * 40, "dirty": True}
    assert data["cleanup"] == "unknown"
    assert data["result"] == "passed"
    assert build.main(["45", "amd64"]) == 0
    assert len(list((checkout / "output/runs").iterdir())) == 2
    assert not (checkout / "output/x86_64").exists()


@pytest.mark.parametrize(
    "args",
    [["44"], ["../45"], ["45", "aarch64"], ["45", "bogus"]],
    ids=["missing-release", "unsafe-release", "cross-arch", "unsupported-arch"],
)
def test_validation_never_calls_builder(checkout, monkeypatch, args):
    command = Mock()
    monkeypatch.setattr(build.results, "command", command)
    assert build.main(args) == 1
    command.assert_not_called()
    _, data = report(checkout)
    assert data["failure_phase"] == "preflight"
    assert data["error"] == "ValueError"


@pytest.mark.parametrize("count", [0, 2], ids=["missing", "ambiguous"])
def test_success_requires_exactly_one_image(checkout, monkeypatch, capsys, count):
    def command(_argv, _root, env, _report):
        output = Path(env["OUTPUT_DIR"]) / "x86_64"
        output.mkdir()
        for index in range(count):
            (output / f"{index}.qcow2").touch()
        return 0

    monkeypatch.setattr(build.results, "command", command)
    assert build.main([]) == 1
    _, data = report(checkout)
    assert data["failure_phase"] == "artifact_selection"
    assert "IMAGE_PATH=" not in capsys.readouterr().out


@pytest.mark.parametrize("failure", [19, OSError("secret"), KeyboardInterrupt()], ids=["exit", "os", "interrupt"])
def test_failures_persist_without_exception_text(checkout, monkeypatch, capsys, failure):
    def command(*_args):
        if isinstance(failure, BaseException):
            raise failure
        return failure

    monkeypatch.setattr(build.results, "command", command)
    expected = 130 if isinstance(failure, KeyboardInterrupt) else (19 if failure == 19 else 1)
    assert build.main([]) == expected
    path, data = report(checkout)
    assert data["failure_phase"] == "build_command"
    assert data["exit_code"] == expected
    assert "secret" not in path.read_text()
    assert "IMAGE_PATH=" not in capsys.readouterr().out


@pytest.mark.usefixtures("checkout")
def test_report_failure_prevents_build(monkeypatch):
    command = Mock()
    monkeypatch.setattr(build.results, "command", command)
    monkeypatch.setattr(build.results, "write_report", Mock(side_effect=OSError("secret")))
    assert build.main([]) == 1
    command.assert_not_called()


def test_git_identity_is_allowlisted(monkeypatch):
    identity = sys.modules["workflow_results"]
    responses = [Mock(stdout="f" * 40 + "\n"), Mock(stdout=" M private-name\n")]
    run = Mock(side_effect=responses)
    monkeypatch.setattr(identity.subprocess, "run", run)
    assert identity.source_identity(Path.cwd()) == {"commit": "f" * 40, "dirty": True}
    assert all(isinstance(call.args[0], list) for call in run.call_args_list)
    monkeypatch.setattr(identity.subprocess, "run", Mock(side_effect=OSError("credential")))
    assert identity.source_identity(Path.cwd()) == {"commit": None, "dirty": None}


def test_private_report_permissions(checkout, monkeypatch):
    monkeypatch.setattr(build.results, "command", lambda *_: 7)
    assert build.main([]) == 7
    path, _ = report(checkout)
    assert path.stat().st_mode & 0o077 == 0
    assert path.parent.stat().st_mode & 0o077 == 0
    assert os.path.commonpath([path, checkout]) == str(checkout)


def test_named_builder_inherits_terminal_for_interactive_sudo(checkout, monkeypatch):
    child = Mock()
    popen = Mock(return_value=child)

    def wait():
        directory = Path(popen.call_args.kwargs["env"]["OUTPUT_DIR"])
        output = directory / "x86_64"
        output.mkdir()
        (output / "image.qcow2").touch()
        return 0

    child.wait.side_effect = wait
    monkeypatch.setattr(build.results.subprocess, "Popen", popen)
    assert build.main([]) == 0
    popen.assert_called_once()
    assert popen.call_args.args[0] == ["bash", "scripts/build.sh", "45", "x86_64"]
    assert popen.call_args.kwargs == {
        "cwd": checkout,
        "env": dict(os.environ, OUTPUT_DIR=str(report(checkout)[0].parent)),
        "start_new_session": False,
    }
    child.wait.assert_called_once_with()
    child.send_signal.assert_not_called()
