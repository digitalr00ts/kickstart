"""Benchmark wrapper regressions without running tasks or touching caches."""

import importlib.util
import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

SPEC = importlib.util.spec_from_file_location(
    "benchmark_checks", Path(__file__).resolve().parents[1] / "scripts/benchmark-checks.py"
)
benchmark = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(benchmark)


@pytest.fixture
def bench(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "ROOT", tmp_path)
    runner = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(benchmark.subprocess, "run", runner)
    monkeypatch.setattr(benchmark.time, "perf_counter", Mock(side_effect=range(100)))
    return tmp_path, runner


def test_sequential_tasks_and_timing_without_json(bench, capsys):
    root, runner = bench
    assert benchmark.main(["--label", "warm"]) == 0
    assert [call.args[0] for call in runner.call_args_list] == [["mise", "run", task] for task in benchmark.TASKS]
    for call in runner.call_args_list:
        assert call.kwargs == {"cwd": root, "check": False}
    assert not list(root.iterdir())
    output = capsys.readouterr().out
    assert "operator-provided observation" in output
    assert "No caches are removed" in output
    assert output.count("TIME:") == 3
    assert "TOTAL: 7.000s" in output


def test_default_json_location_is_opt_in_and_label_is_not_a_path(bench):
    root, _runner = bench
    assert benchmark.main(["--label", "../../cold", "--json"]) == 0
    files = list((root / "output/benchmarks").glob("*.json"))
    assert len(files) == 1
    report = json.loads(files[0].read_text())
    assert report["label"] == "../../cold"
    assert report["label_source"] == "operator_observation"
    assert report["total_seconds"] == 7
    assert [entry["seconds"] for entry in report["tasks"]] == [1, 1, 1]
    assert "skipped tests" in report["limitations"]


@pytest.mark.parametrize("failed_index", [0, 1, 2], ids=["python", "artifacts", "workflows"])
def test_failure_stops_tasks_and_persists_partial_timings(bench, failed_index, capsys):
    root, runner = bench
    runner.side_effect = [subprocess.CompletedProcess([], code) for code in [0] * failed_index + [9]]
    assert benchmark.main(["--label", "cold", "--json", "output/benchmarks/failure.json"]) == 9
    assert runner.call_count == failed_index + 1
    report = json.loads((root / "output/benchmarks/failure.json").read_text())
    assert report["returncode"] == 9
    assert report["tasks"][failed_index]["status"] == "failed"
    for entry in report["tasks"][failed_index + 1 :]:
        assert entry == {"task": entry["task"], "status": "not_run", "seconds": None, "returncode": None}
    assert capsys.readouterr().out.count("NOT RUN:") == 2 - failed_index


@pytest.mark.parametrize(
    ("failure", "status"),
    [(FileNotFoundError("mise missing"), 127), (KeyboardInterrupt(), 130)],
    ids=["missing-mise", "interrupt"],
)
def test_launch_failure_and_interrupt_are_recorded(bench, failure, status):
    root, runner = bench
    runner.side_effect = failure
    assert benchmark.main(["--json", "result.json"]) == status
    assert runner.call_count == 1
    report = json.loads((root / "result.json").read_text())
    assert report["tasks"][0]["error"]
    assert report["returncode"] == status


def test_signal_exit_is_not_lost(bench):
    bench[1].return_value.returncode = -15
    assert benchmark.main([]) == 143


@pytest.mark.parametrize("task_status", [0, 8], ids=["success", "existing-failure"])
def test_json_write_error_does_not_mask_task_failure(bench, monkeypatch, task_status, capsys):
    bench[1].return_value.returncode = task_status
    monkeypatch.setattr(Path, "write_text", Mock(side_effect=PermissionError("denied")))
    assert benchmark.main(["--json"]) == (task_status or 1)
    assert "Cannot write benchmark JSON" in capsys.readouterr().err


def test_absolute_json_destination(bench):
    destination = bench[0] / "custom/report.json"
    assert benchmark.main(["--json", str(destination)]) == 0
    assert destination.is_file()


def test_child_skip_and_failure_output_remains_visible(bench, capsys):
    def run(*_args, **_kwargs):
        print("SKIPPED [1] optional prerequisite unavailable")
        print("FAILED explicit regression")
        return subprocess.CompletedProcess([], 1)

    bench[1].side_effect = run
    assert benchmark.main([]) == 1
    output = capsys.readouterr().out
    assert "SKIPPED [1] optional prerequisite unavailable" in output
    assert "FAILED explicit regression" in output
