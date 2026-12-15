from alpaca.benchmark.executor import run_benchmark_targets, shared_instance_name
from alpaca.benchmark.main import (
    CHANGED, FAILED, PASSED, STORED_SOURCE, LIVE_SOURCE, _resolve_targets, _set_rerun_baselines, benchmark_outcome
)
from alpaca.benchmark.report import build_report_text
from alpaca.benchmark.utils import validate_rerun_threshold
from alpaca.cli.run_start import run_benchmark
from alpaca.exceptions import OasisAlpacaConfigError, OasisAlpacaError
from pathlib import Path
from unittest import mock

import pytest


PIWIND = "https://github.com/OasisLMF/OasisPiWind"
BASELINE = {"name": "PiWind 2.5.9 (baseline, from S3)", "runtime_seconds": 200.0, "threshold": 10.0}


def _write_run(directory, seconds):
    """Lay out one run's results the way a download does."""
    directory = Path(directory)
    (directory / "losses-20261210000000" / "output").mkdir(parents=True, exist_ok=True)
    (directory / "losses-20261210000000" / "output" / "summary.csv").write_text("a,b\n1,2\n")
    (directory / "result.txt").write_text(f"COMPLETED: oasislmf.manager.interface in {seconds}s\n")


def _entry(tmp_path, rerun_against=BASELINE, label="PiWind-2.5.10", test=None):
    entry = {
        "label": label, "model": "PiWind", "test": test, "version": "2.5.10",
        "run_config": {
            "label": label, "REPO_LOCATION": PIWIND, "OASISLMF_VERSION": "2.5.10", "EC2_NAME": f"Alpaca {label}",
            "PATH_TO_OASISLMF_JSON": f"tests/{test}/oasislmf.json" if test else "./oasislmf.json",
            "RESULT_DIRECTORY": str(tmp_path / label),
        },
    }
    if rerun_against:
        entry["rerun_against"] = rerun_against
    return entry


def _fake_controller(first_seconds, rerun_seconds=None, rerun_fails=False):
    """A RemoteController stand-in: the first run takes first_seconds, a rerun rerun_seconds."""
    controller = mock.MagicMock()

    def run_commands(commands, log_condition=None, check=False):
        if rerun_fails and "/rerun" in commands[-1]:
            raise OasisAlpacaError("Command failed with exit status 1: oasislmf model run")

    def download_results(from_path, to_path):
        _write_run(to_path, rerun_seconds if "/rerun/" in from_path else first_seconds)

    controller.run_commands.side_effect = run_commands
    controller.download_results.side_effect = download_results
    remote_controller = mock.MagicMock()
    remote_controller.return_value.__enter__.return_value = controller
    return remote_controller, controller


def _run(tmp_path, remote_controller, entries):
    with mock.patch("alpaca.benchmark.executor.RemoteController", remote_controller), \
            mock.patch("alpaca.benchmark.executor.model_main") as model_main:
        results = run_benchmark_targets(entries, "sequential")
    model_main.assert_not_called()
    return results


# --- config -----------------------------------------------------------------------------------

def test_validate_rerun_threshold_defaults_to_ten_percent_and_allows_off():
    assert validate_rerun_threshold({}) == 10.0
    assert validate_rerun_threshold({"RERUN_THRESHOLD": 0}) == 0.0
    assert validate_rerun_threshold({"RERUN_THRESHOLD": 25}) == 25.0


def test_validate_rerun_threshold_rejects_a_negative_threshold():
    with pytest.raises(OasisAlpacaConfigError):
        validate_rerun_threshold({"RERUN_THRESHOLD": -5})


# --- rerunning --------------------------------------------------------------------------------

def test_a_run_close_to_its_baseline_is_not_rerun(tmp_path):
    remote_controller, controller = _fake_controller(215)

    [result] = _run(tmp_path, remote_controller, [_entry(tmp_path)])

    assert controller.run_commands.call_count == 1
    assert result["runtime_seconds"] == 215
    assert "rerun" not in result
    assert not (tmp_path / "PiWind-2.5.10-first-run").exists()


@pytest.mark.parametrize("first_seconds, change", [(260, 30.0), (150, -25.0)])
def test_a_run_far_from_its_baseline_either_way_is_rerun_once_and_the_rerun_reported(tmp_path, first_seconds, change):
    remote_controller, controller = _fake_controller(first_seconds, rerun_seconds=205)

    [result] = _run(tmp_path, remote_controller, [_entry(tmp_path)])

    assert remote_controller.call_count == 1
    assert [call.args[0] for call in controller.download_results.call_args_list] == [
        "/home/ubuntu/alpaca_tests/run/runs", "/home/ubuntu/alpaca_tests/run/rerun/runs",
    ]
    assert "drop_caches" in " ".join(controller.run_commands.call_args_list[1].args[0])
    assert result["status"] == "success"
    assert result["runtime_seconds"] == 205
    first_run = tmp_path / "PiWind-2.5.10-first-run"
    assert "in 205s" in (tmp_path / "PiWind-2.5.10" / "result.txt").read_text()
    assert f"in {first_seconds}s" in (first_run / "result.txt").read_text()
    assert result["rerun"] == {
        "baseline_seconds": 200.0, "first_seconds": first_seconds, "first_change": change, "threshold": 10.0,
        "first_run_directory": str(first_run), "rerun_failed": False,
    }


def test_a_run_that_reported_no_runtime_is_not_rerun(tmp_path):
    remote_controller, controller = _fake_controller(260)
    controller.download_results.side_effect = lambda from_path, to_path: Path(to_path).mkdir(parents=True, exist_ok=True)

    [result] = _run(tmp_path, remote_controller, [_entry(tmp_path)])

    assert controller.run_commands.call_count == 1
    assert "rerun" not in result


def test_a_failed_rerun_puts_the_first_run_back(tmp_path):
    remote_controller, _ = _fake_controller(260, rerun_fails=True)

    [result] = _run(tmp_path, remote_controller, [_entry(tmp_path)])

    assert result["status"] == "success"
    assert result["runtime_seconds"] == 260
    assert result["rerun"]["rerun_failed"] and result["rerun"]["first_run_directory"] is None
    assert "in 260s" in (tmp_path / "PiWind-2.5.10" / "result.txt").read_text()
    assert not (tmp_path / "PiWind-2.5.10-first-run").exists()


def test_a_run_with_no_baseline_to_check_still_goes_through_model_main(tmp_path):
    with mock.patch("alpaca.benchmark.executor.RemoteController") as remote_controller, \
            mock.patch("alpaca.benchmark.executor.model_main") as model_main:
        run_benchmark_targets([_entry(tmp_path, rerun_against=None)], "sequential")

    model_main.assert_called_once()
    remote_controller.assert_not_called()


# --- which runs get a baseline to check against -----------------------------------------------

def _target(version, source, test=None):
    return {"label": f"PiWind-{version}", "model": "PiWind", "test": test, "version": version, "source": source,
            "run_config": {"OASISLMF_VERSION": version}}


def _stored(runtime=200, status="success"):
    return {"label": "PiWind-2.5.9", "model": "PiWind", "test": None, "version": "2.5.9", "status": status,
            "runtime_seconds": runtime, "step_timings": {}}


def test_live_runs_get_their_groups_stored_baseline_time():
    targets = [_target("2.5.9", STORED_SOURCE), _target("2.5.10", LIVE_SOURCE)]

    _set_rerun_baselines({"OASISLMF_BASELINE_VERSION": "2.5.9"}, targets, {"PiWind-2.5.9": _stored()}, 10.0)

    assert targets[1]["rerun_against"] == BASELINE
    assert "rerun_against" not in targets[0]


@pytest.mark.parametrize("stored", [{}, {"PiWind-2.5.9": _stored(status="failed")}, {"PiWind-2.5.9": _stored(runtime=None)}])
def test_live_runs_without_a_usable_stored_baseline_are_not_rerun(stored):
    targets = [_target("2.5.9", LIVE_SOURCE), _target("2.5.10", LIVE_SOURCE)]

    _set_rerun_baselines({"OASISLMF_BASELINE_VERSION": "2.5.9"}, targets, stored, 10.0)

    assert not any("rerun_against" in target for target in targets)


@pytest.mark.parametrize("repeats, threshold, rerun", [(1, 10.0, True), (3, 10.0, False), (1, 0.0, False)])
def test_stored_baselines_download_first_and_reruns_only_apply_to_single_runs(repeats, threshold, rerun):
    targets = [_target("2.5.9", STORED_SOURCE), _target("2.5.10", LIVE_SOURCE)]
    calls = []

    def run(live, *args):
        calls.append(("run", "rerun_against" in live[0]))
        return [{"label": "PiWind-2.5.10"}]

    def download(config, target):
        calls.append(("download", None))
        return _stored()

    with mock.patch("alpaca.benchmark.main._download_stored_target", side_effect=download), \
            mock.patch("alpaca.benchmark.main.run_benchmark_targets", side_effect=run):
        results = _resolve_targets({"OASISLMF_BASELINE_VERSION": "2.5.9"}, targets, "parallel", "separate", repeats, threshold)

    assert calls == [("download", None), ("run", rerun)]
    assert [result["label"] for result in results] == ["PiWind-2.5.9", "PiWind-2.5.10"]


# --- shared instance names --------------------------------------------------------------------

@pytest.mark.parametrize("tests, name", [
    (["test_1", "test_2", "test_3"], "Alpaca PiWind 2.5.10 (tests 1-3)"),
    (["test_1", "test_3"], "Alpaca PiWind 2.5.10 (tests 1, 3)"),
    (["test_1", "test_2", "test_4", "test_5", "test_7"], "Alpaca PiWind 2.5.10 (tests 1-2, 4-5, 7)"),
    (["wind", "flood"], "Alpaca PiWind 2.5.10 (tests: wind, flood)"),
])
def test_shared_instance_name_lists_the_tests_it_runs(tmp_path, tests, name):
    assert shared_instance_name([_entry(tmp_path, None, f"PiWind-{test}", test) for test in tests]) == name


def test_a_shared_instance_is_launched_with_its_tests_in_its_name(tmp_path):
    entries = [_entry(tmp_path, None, f"PiWind-{test}-2.5.10", test) for test in ("test_1", "test_2")]
    remote_controller, _ = _fake_controller(100)

    with mock.patch("alpaca.benchmark.executor.RemoteController", remote_controller):
        run_benchmark_targets(entries, "sequential", "shared")

    assert remote_controller.call_args.args[0]["EC2_NAME"] == "Alpaca PiWind 2.5.10 (tests 1-2)"
    assert entries[0]["run_config"]["EC2_NAME"] == "Alpaca PiWind-test_1-2.5.10"


# --- outcome and exit status ------------------------------------------------------------------

def _output(statuses=("success", "success"), comparison="pass", repeat_differences=None):
    results = [{"status": status, "repeat_output_differences": repeat_differences or []} for status in statuses]
    return {"results": results, "comparison": [{"report": {"status": comparison}}], "report_path": "report.txt"}


@pytest.mark.parametrize("output, outcome", [
    (_output(), PASSED),
    (_output(comparison="fail"), CHANGED),
    (_output(("success", "failed"), comparison="fail"), FAILED),
    (_output(repeat_differences=["repeat 2"]), FAILED),
])
def test_benchmark_outcome_tells_a_change_from_a_failure(output, outcome):
    assert benchmark_outcome(output) == outcome


@pytest.mark.parametrize("output, status", [(_output(comparison="fail"), 3), (_output(("failed",)), 1)])
def test_the_command_exits_3_for_changed_outputs_and_1_for_a_failure(output, status):
    with mock.patch("alpaca.cli.run_start.benchmark_main", return_value=output), pytest.raises(SystemExit) as exited:
        run_benchmark(["config.json"])
    assert exited.value.code == status


def test_the_command_exits_normally_when_the_benchmark_passed():
    with mock.patch("alpaca.cli.run_start.benchmark_main", return_value=_output()):
        run_benchmark(["config.json"])


# --- report -----------------------------------------------------------------------------------

def _result(version, runtime, is_baseline=False, **extra):
    return {"label": f"PiWind-{version}", "model": "PiWind", "test": None, "version": version, "status": "success",
            "runtime_seconds": runtime, "step_timings": {}, "is_baseline": is_baseline, "source": LIVE_SOURCE, **extra}


def test_the_report_lists_each_rerun_and_where_the_first_run_is():
    rerun = {"baseline_seconds": 200.0, "first_seconds": 260.4, "first_change": 30.2, "threshold": 10.0,
             "first_run_directory": "runs/PiWind-2.5.10-first-run", "rerun_failed": False}
    text = build_report_text([_result("2.5.9", 200, True), _result("2.5.10", 205, rerun=rerun)], [])

    assert ("Reruns (more than 10% either way from the stored baseline's time, so run once more on the same instance):\n"
            "- PiWind 2.5.10: first run 260s (+30.2% vs baseline); the rerun is reported above, the first run is kept in "
            "runs/PiWind-2.5.10-first-run\n") in text


def test_the_report_says_when_a_rerun_failed():
    rerun = {"baseline_seconds": 200.0, "first_seconds": 260, "first_change": 30.0, "threshold": 10.0,
             "first_run_directory": None, "rerun_failed": True}
    text = build_report_text([_result("2.5.9", 200, True), _result("2.5.10", 260, rerun=rerun)], [])

    assert "- PiWind 2.5.10: first run 260s (+30.0% vs baseline); the rerun failed, so the first run is reported" in text


def test_the_report_has_no_reruns_section_without_reruns():
    assert "Reruns" not in build_report_text([_result("2.5.9", 200, True), _result("2.5.10", 205)], [])
