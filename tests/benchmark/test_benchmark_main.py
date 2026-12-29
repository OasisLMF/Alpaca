from alpaca.benchmark.main import benchmark_failed, main
from alpaca.benchmark.report import run_name
from alpaca.benchmark.s3_baseline import upload_baseline
from alpaca.exceptions import OasisAlpacaConfigError, OasisAlpacaError
from datetime import datetime, timezone
from moto import mock_aws
from pathlib import Path
from unittest import mock

import boto3
import logging
import pytest
import json


CONFIG_PATH = Path(__file__).parent.parent / "config.json"
PIWIND = "https://github.com/OasisLMF/OasisPiWind"


def _write_config(tmp_path, overrides=None):
    config = {
        "AMI_ID": "id",
        "SECURITY_GROUP_ID": "group id",
        "SUBNET_ID": "mr subnet",
        "IAM_INSTANCE_PROFILE": "profile",
        "REPO_LOCATIONS": [PIWIND],
        "PATH_TO_OASISLMF_JSON": "./oasislmf.json",
        "OASISLMF_VERSIONS": ["2.3.3", "2.4.9"],
        "EXECUTION_MODE": "sequential",
        # Default RESULT_DIRECTORY into tmp_path so main()'s report-writing step never
        # touches the real working directory during a test.
        "RESULT_DIRECTORY": str(tmp_path / "runs"),
        **(overrides or {}),
    }
    config_path = tmp_path / "benchmark.json"
    config_path.write_text(json.dumps(config))
    return config_path


def _write_output_files(directory, files):
    output_dir = Path(directory) / "output"
    output_dir.mkdir(parents=True)
    for name, content in files.items():
        (output_dir / name).write_text(content)


def _group_for(output, name):
    """Pull one group's comparison out of output['comparison'] (a list, one entry per
    distinct model and test - see alpaca.benchmark.main._compare_targets).
    """
    return next(group for group in output["comparison"] if group["group"] == name)


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_returns_structured_results_for_every_target(mock_model_main, mock_build_comparison, tmp_path):
    """Test that main runs every target (reusing model_main) and returns their results."""
    mock_build_comparison.return_value = {"reference": "PiWind 2.3.3", "status": "pass", "comparisons": []}
    config_path = _write_config(tmp_path)

    output = main(config_path)

    assert mock_model_main.call_count == 2
    assert sorted(output["results"], key=lambda r: r["version"]) == [
        {
            "label": "PiWind-2.3.3", "model": "PiWind", "test": None, "version": "2.3.3", "status": "success",
            "runtime_seconds": mock.ANY, "total_runtime_seconds": mock.ANY, "step_timings": {}, "repeat_runtimes": [],
            "memory": None,
            "source": "live", "is_baseline": False,
        },
        {
            "label": "PiWind-2.4.9", "model": "PiWind", "test": None, "version": "2.4.9", "status": "success",
            "runtime_seconds": mock.ANY, "total_runtime_seconds": mock.ANY, "step_timings": {}, "repeat_runtimes": [],
            "memory": None,
            "source": "live", "is_baseline": False,
        },
    ]


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_passes_distinct_versions_to_each_target(mock_model_main, mock_build_comparison, tmp_path):
    """Test that every OASISLMF_VERSIONS entry gets its own target."""
    mock_build_comparison.return_value = {"reference": "PiWind 2.3.3", "status": "pass", "comparisons": []}
    config_path = _write_config(tmp_path)

    main(config_path)

    versions_called = {call.args[0]["OASISLMF_VERSION"] for call in mock_model_main.call_args_list}
    assert versions_called == {"2.3.3", "2.4.9"}


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_a_target_per_version_and_branch(mock_model_main, mock_build_comparison, tmp_path):
    """Test that versions and branches can be benchmarked against each other in one run."""
    mock_build_comparison.return_value = {"reference": "PiWind 2.4.9", "status": "pass", "comparisons": []}
    config_path = _write_config(tmp_path, {"OASISLMF_VERSIONS": ["2.4.9"], "OASISLMF_BRANCHES": ["stable/2.5.x"]})

    output = main(config_path)

    assert mock_model_main.call_count == 2
    assert [result["version"] for result in output["results"]] == ["2.4.9", "branch:stable/2.5.x"]


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_every_location_at_every_version(mock_model_main, mock_build_comparison, tmp_path):
    """Test that REPO_LOCATIONS multiplies out against the OasisLMF versions."""
    mock_build_comparison.return_value = {"reference": "PiWind 2.3.3", "status": "pass", "comparisons": []}
    config_path = _write_config(tmp_path, {"REPO_LOCATIONS": [PIWIND, "https://github.com/OasisLMF/OasisLeague"]})

    output = main(config_path)

    assert mock_model_main.call_count == 4
    assert [(result["model"], result["version"]) for result in output["results"]] == [
        ("PiWind", "2.3.3"), ("PiWind", "2.4.9"), ("League", "2.3.3"), ("League", "2.4.9"),
    ]


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_never_compares_one_model_against_another(mock_model_main, mock_build_comparison, tmp_path):
    """The core bug this fixes: two REPO_LOCATIONS entries must each get their own
    comparison group, never diffed against each other.
    """
    mock_build_comparison.side_effect = lambda reference, targets, tolerance: {
        "reference": reference[0], "status": "pass",
        "comparisons": [{"target": name, "status": "pass", "different_files": []} for name, _ in targets],
    }
    config_path = _write_config(tmp_path, {"REPO_LOCATIONS": [PIWIND, "https://github.com/OasisLMF/OasisLeague"]})

    output = main(config_path)

    assert len(output["comparison"]) == 2
    assert {group["group"] for group in output["comparison"]} == {"PiWind", "League"}
    piwind_report = _group_for(output, "PiWind")["report"]
    league_report = _group_for(output, "League")["report"]
    assert piwind_report["reference"].startswith("PiWind")
    assert all(comparison["target"].startswith("PiWind") for comparison in piwind_report["comparisons"])
    assert league_report["reference"].startswith("League")
    assert all(comparison["target"].startswith("League") for comparison in league_report["comparisons"])


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_compares_one_model_while_skipping_another_with_only_one_target(mock_model_main, mock_build_comparison, tmp_path):
    """One model having enough targets to compare doesn't require every model to."""
    mock_build_comparison.return_value = {"reference": "PiWind 2.3.3", "status": "pass", "comparisons": []}
    config_path = _write_config(tmp_path, {"REPO_LOCATIONS": [PIWIND, "https://github.com/OasisLMF/OasisLeague"]})
    config = json.loads(config_path.read_text())
    config_path.write_text(json.dumps(config))
    # PiWind gets both versions (2 targets), League only needs one live call mocked out -
    # simulate by having model_main raise for League's second target so only one succeeds.
    mock_model_main.side_effect = [None, None, None, RuntimeError("boom")]

    output = main(config_path)

    piwind_group = _group_for(output, "PiWind")
    league_group = _group_for(output, "League")
    assert piwind_group["report"] is not None
    assert league_group["report"] is None
    assert "fewer than two of this group's targets succeeded" in league_group["skip_reason"]


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_marks_target_failed_when_model_main_raises(mock_model_main, tmp_path):
    """Test that a target whose model_main call raises is reported as failed, not propagated."""
    mock_model_main.side_effect = [None, RuntimeError("boom")]
    config_path = _write_config(tmp_path)

    output = main(config_path)

    statuses = sorted(r["status"] for r in output["results"])
    assert statuses == ["failed", "success"]


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_skips_comparison_when_a_target_failed(mock_model_main, tmp_path, caplog):
    """Test that comparison is skipped, with a warning, when fewer than two targets succeed."""
    mock_model_main.side_effect = [None, RuntimeError("boom")]
    config_path = _write_config(tmp_path)

    with caplog.at_level(logging.WARNING, logger="alpaca.benchmark.main"):
        output = main(config_path)

    assert _group_for(output, "PiWind")["report"] is None
    assert "Skipping result comparison" in caplog.text


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_reports_pass_when_outputs_identical(mock_model_main, tmp_path, capsys):
    """Test that main compares every target's output directory and reports a pass."""
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.3.3", {"summary.csv": "a,b\n1,2\n"})
    _write_output_files(results_dir / "PiWind-2.4.9", {"summary.csv": "a,b\n1,2\n"})
    config_path = _write_config(tmp_path, {"RESULT_DIRECTORY": str(results_dir)})

    output = main(config_path)

    assert _group_for(output, "PiWind")["report"]["status"] == "pass"
    assert "PASS:\nOutputs identical" in capsys.readouterr().out


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_reports_fail_when_outputs_differ(mock_model_main, tmp_path, capsys):
    """Test that main reports the differing file names when outputs don't match."""
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.3.3", {"summary.csv": "a,b\n1,2\n"})
    _write_output_files(results_dir / "PiWind-2.4.9", {"summary.csv": "a,b\n1,3\n"})
    config_path = _write_config(tmp_path, {"RESULT_DIRECTORY": str(results_dir)})

    output = main(config_path)

    report = _group_for(output, "PiWind")["report"]
    assert report["status"] == "fail"
    assert report["comparisons"][0]["different_files"] == ["summary.csv"]
    assert "FAIL:\nFiles different:\n- summary.csv" in capsys.readouterr().out


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_compares_every_other_target_against_the_fastest(mock_model_main, tmp_path):
    """Test that the fastest run is the reference every other target is diffed against,
    rather than whichever target happens to be configured first.
    """
    results_dir = tmp_path / "results"
    for target, seconds, summary in [
        ("PiWind-2.3.3", "210.5", "a,b\n1,2\n"), ("PiWind-2.4.9", "165.75", "a,b\n1,2\n"), ("PiWind-2.5.6", "300.25", "a,b\n1,3\n"),
    ]:
        result_file = results_dir / target / "losses-x" / "result.txt"
        result_file.parent.mkdir(parents=True)
        result_file.write_text(f"COMPLETED: oasislmf.manager.interface in {seconds}s\n")
        _write_output_files(results_dir / target, {"summary.csv": summary})
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.3.3", "2.4.9", "2.5.6"], "RESULT_DIRECTORY": str(results_dir),
    })

    output = main(config_path)

    report = _group_for(output, "PiWind")["report"]
    assert report["reference"] == "PiWind 2.4.9"
    assert report["comparisons"] == [
        {"target": "PiWind 2.3.3", "status": "pass", "different_files": [], "only_in_reference": [], "only_in_target": [], "matching_files": 1},
        {"target": "PiWind 2.5.6", "status": "fail", "different_files": ["summary.csv"], "only_in_reference": [], "only_in_target": [],
         "matching_files": 0},
    ]


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_still_reports_when_a_targets_output_cannot_be_read(mock_model_main, tmp_path, capsys):
    """A run whose results didn't download leaves nothing to diff, but its timings and the
    other targets' are still worth reporting, so the report isn't lost to an exception.
    """
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.3.3", {"summary.csv": "a,b\n1,2\n"})
    config_path = _write_config(tmp_path, {"RESULT_DIRECTORY": str(results_dir)})

    output = main(config_path)

    assert _group_for(output, "PiWind")["report"] is None
    assert "Output comparison skipped: No 'output' directory found" in capsys.readouterr().out
    assert "Benchmark Report" in output["report_path"].read_text()


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_treats_tiny_numeric_differences_as_a_pass(mock_model_main, tmp_path, capsys):
    """Two runs of the same model rarely produce byte-identical loss tables, so a tiny
    numeric difference (well within the default tolerance) should still report a pass.
    """
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.3.3", {"summary.csv": "a,b\n1,2.0000001\n"})
    _write_output_files(results_dir / "PiWind-2.4.9", {"summary.csv": "a,b\n1,2.0000002\n"})
    config_path = _write_config(tmp_path, {"RESULT_DIRECTORY": str(results_dir)})

    output = main(config_path)

    assert _group_for(output, "PiWind")["report"]["status"] == "pass"
    assert "PASS:\nOutputs identical" in capsys.readouterr().out


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_respects_configured_comparison_tolerance(mock_model_main, tmp_path, capsys):
    """Test that COMPARISON_TOLERANCE from the config reaches the comparison."""
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.3.3", {"summary.csv": "a,b\n1,2.0\n"})
    _write_output_files(results_dir / "PiWind-2.4.9", {"summary.csv": "a,b\n1,2.001\n"})
    config_path = _write_config(tmp_path, {"RESULT_DIRECTORY": str(results_dir), "COMPARISON_TOLERANCE": "0.01"})

    output = main(config_path)

    assert _group_for(output, "PiWind")["report"]["status"] == "pass"


def test_main_raises_on_invalid_comparison_tolerance(tmp_path):
    """Test that an invalid COMPARISON_TOLERANCE is rejected before any target runs."""
    config_path = _write_config(tmp_path, {"COMPARISON_TOLERANCE": "not-a-number"})

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)


@pytest.mark.parametrize("overrides", [
    {"DISK_THROUGHPUT": 800},
    {"S3_MAX_CONCURRENT_REQUESTS": 0},
])
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_rejects_disk_and_s3_settings_aws_would_refuse_before_any_target_runs(mock_model_main, tmp_path, overrides):
    config_path = _write_config(tmp_path, overrides)

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)

    mock_model_main.assert_not_called()


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_a_single_target_when_only_one_version_is_configured(mock_model_main, tmp_path, capsys):
    """Test that one target still runs, with no comparison and a clear reason (not 'a target
    failed') for why it was skipped.
    """
    config_path = _write_config(tmp_path, {"OASISLMF_VERSIONS": ["2.5.6"]})

    output = main(config_path)

    assert mock_model_main.call_count == 1
    assert [r["version"] for r in output["results"]] == ["2.5.6"]
    assert _group_for(output, "PiWind")["report"] is None
    assert "only one target for this group" in capsys.readouterr().out


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_raises_when_no_versions_or_branches_are_configured(mock_model_main, tmp_path):
    """Test that a benchmark with nothing pinned is rejected before any EC2 spend, rather
    than quietly running against whatever PyPI's latest release happens to be.
    """
    config_path = _write_config(tmp_path, {"OASISLMF_VERSIONS": []})

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)

    mock_model_main.assert_not_called()


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_raises_when_no_repo_locations_are_configured(mock_model_main, tmp_path):
    """Test that a benchmark with no model to run is rejected before any EC2 spend."""
    config_path = _write_config(tmp_path, {"REPO_LOCATIONS": []})

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)

    mock_model_main.assert_not_called()


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_a_branch_only_benchmark(mock_model_main, tmp_path):
    """Test that branches alone are enough to benchmark, with no versions configured."""
    config_path = _write_config(tmp_path, {"OASISLMF_VERSIONS": [], "OASISLMF_BRANCHES": ["main", "stable/2.5.x"]})

    output = main(config_path)

    assert mock_model_main.call_count == 2
    assert [r["version"] for r in output["results"]] == ["branch:main", "branch:stable/2.5.x"]
    assert [call.args[0]["OASISLMF_BRANCH"] for call in mock_model_main.call_args_list] == ["main", "stable/2.5.x"]


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.main.download_baseline")
@mock.patch("alpaca.benchmark.main.resolve_stored_versions")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_takes_a_stored_version_from_the_bucket_instead_of_running_it(
    mock_model_main, mock_resolve_stored, mock_download_baseline, mock_upload_baseline, tmp_path, capsys
):
    """Test that a version already held in BENCHMARK_BUCKET is downloaded and compared
    against, rather than being run on EC2 again.
    """
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.5.6", {"summary.csv": "a,b\n1,2\n"})
    mock_resolve_stored.return_value = {("PiWind", None, "2.5.4")}

    def fake_download(bucket, model, test, version, local_directory, config):
        _write_output_files(local_directory, {"summary.csv": "a,b\n1,2\n"})
        return Path(local_directory)

    mock_download_baseline.side_effect = fake_download
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "RESULT_DIRECTORY": str(results_dir),
    })

    output = main(config_path)

    assert mock_model_main.call_count == 1
    mock_download_baseline.assert_called_once()
    assert mock_download_baseline.call_args.args[0] == "s3://alpaca-benchmark"
    assert mock_download_baseline.call_args.args[1] == "PiWind"
    assert mock_download_baseline.call_args.args[2] is None
    assert mock_download_baseline.call_args.args[3] == "2.5.4"
    mock_upload_baseline.assert_not_called()
    assert _group_for(output, "PiWind")["report"]["status"] == "pass"
    assert [run_name(r) for r in output["results"]] == ["PiWind 2.5.6", "PiWind 2.5.4 (from S3)"]
    assert "PASS:\nOutputs identical" in capsys.readouterr().out


@mock.patch("alpaca.benchmark.main.download_baseline")
@mock.patch("alpaca.benchmark.main.resolve_stored_versions")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_times_a_stored_target_from_its_published_metrics(
    mock_model_main, mock_resolve_stored, mock_download_baseline, tmp_path
):
    """A stored baseline's published performance metrics are read like a live run's, so it
    joins the ranking and the timing table, and can even be the quickest.
    """
    results_dir = tmp_path / "results"
    result_file = results_dir / "PiWind-2.5.6" / "losses-x" / "result.txt"
    result_file.parent.mkdir(parents=True)
    result_file.write_text("COMPLETED: oasislmf.manager.interface in 210.50s\n")
    _write_output_files(results_dir / "PiWind-2.5.6", {"summary.csv": "a,b\n1,2\n"})
    mock_resolve_stored.return_value = {("PiWind", None, "2.5.4")}

    def fake_download(bucket, model, test, version, local_directory, config):
        _write_output_files(local_directory, {"summary.csv": "a,b\n1,2\n"})
        Path(local_directory, "result.txt").write_text("COMPLETED: oasislmf.manager.interface in 165.75s\n")
        return Path(local_directory)

    mock_download_baseline.side_effect = fake_download
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "RESULT_DIRECTORY": str(results_dir),
    })

    output = main(config_path)

    stored_result = output["results"][1]
    assert stored_result["runtime_seconds"] == 166
    assert stored_result["step_timings"] == {"oasislmf.manager.interface": 165.75}
    assert _group_for(output, "PiWind")["report"]["reference"] == "PiWind 2.5.4 (from S3)"
    report_text = output["report_path"].read_text()
    assert "- PiWind 2.5.4 (from S3): success (166s)" in report_text
    assert "210.50 (+27.0%)" in report_text


@mock.patch("alpaca.benchmark.main.download_baseline")
@mock.patch("alpaca.benchmark.main.resolve_stored_versions")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_compares_stored_targets_that_have_no_runtimes(
    mock_model_main, mock_resolve_stored, mock_download_baseline, tmp_path, caplog
):
    """Two stored baselines with no recorded runtimes can't be ranked, but their outputs are
    still worth diffing, so the first one stands in as the reference.
    """
    results_dir = tmp_path / "results"
    mock_resolve_stored.return_value = {("PiWind", None, "2.5.6"), ("PiWind", None, "2.5.4")}

    def fake_download(bucket, model, test, version, local_directory, config):
        _write_output_files(local_directory, {"summary.csv": "a,b\n1,2\n"})
        return Path(local_directory)

    mock_download_baseline.side_effect = fake_download
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "RESULT_DIRECTORY": str(results_dir),
    })

    with caplog.at_level(logging.WARNING, logger="alpaca.benchmark.main"):
        output = main(config_path)

    report = _group_for(output, "PiWind")["report"]
    assert report["reference"] == "PiWind 2.5.6 (from S3)"
    assert report["status"] == "pass"
    assert "No target reported a runtime" in caplog.text


@mock.patch("alpaca.benchmark.main.download_baseline")
@mock.patch("alpaca.benchmark.main.resolve_stored_versions")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_nothing_when_the_only_version_is_already_stored(
    mock_model_main, mock_resolve_stored, mock_download_baseline, tmp_path, capsys
):
    """A single version that's already in the bucket is a no-op: it's taken from there, so
    there's no run and nothing to compare it against.
    """
    mock_resolve_stored.return_value = {("PiWind", None, "2.5.6")}
    mock_download_baseline.side_effect = lambda bucket, model, test, version, local_directory, config: Path(local_directory)
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6"], "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
    })

    output = main(config_path)

    mock_model_main.assert_not_called()
    assert [run_name(r) for r in output["results"]] == ["PiWind 2.5.6 (from S3)"]
    assert "only one target for this group" in capsys.readouterr().out


@mock.patch("alpaca.benchmark.main.download_baseline")
@mock.patch("alpaca.benchmark.main.resolve_stored_versions")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_nothing_when_every_version_is_already_stored(
    mock_model_main, mock_resolve_stored, mock_download_baseline, tmp_path
):
    """Every target coming from the bucket means no EC2 run at all, which must not trip the
    executor up on having nothing to run.
    """
    results_dir = tmp_path / "results"
    mock_resolve_stored.return_value = {("PiWind", None, "2.5.6"), ("PiWind", None, "2.5.4")}

    def fake_download(bucket, model, test, version, local_directory, config):
        _write_output_files(local_directory, {"summary.csv": "a,b\n1,2\n"})
        return Path(local_directory)

    mock_download_baseline.side_effect = fake_download
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "RESULT_DIRECTORY": str(results_dir),
    })

    output = main(config_path)

    mock_model_main.assert_not_called()
    assert mock_download_baseline.call_count == 2
    assert [run_name(r) for r in output["results"]] == ["PiWind 2.5.6 (from S3)", "PiWind 2.5.4 (from S3)"]


@mock.patch("alpaca.benchmark.main.download_baseline")
@mock.patch("alpaca.benchmark.main.resolve_stored_versions")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_reports_a_stored_target_with_no_recorded_runtime(
    mock_model_main, mock_resolve_stored, mock_download_baseline, tmp_path
):
    """A baseline published before performance metrics were stored still has usable output,
    so it's compared, just never ranked as the quickest.
    """
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.5.6", {"summary.csv": "a,b\n1,2\n"})
    mock_resolve_stored.return_value = {("PiWind", None, "2.5.4")}

    def fake_download(bucket, model, test, version, local_directory, config):
        _write_output_files(local_directory, {"summary.csv": "a,b\n1,2\n"})
        return Path(local_directory)

    mock_download_baseline.side_effect = fake_download
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "RESULT_DIRECTORY": str(results_dir),
    })

    output = main(config_path)

    stored_result = output["results"][1]
    assert stored_result["runtime_seconds"] is None
    assert _group_for(output, "PiWind")["report"]["reference"] == "PiWind 2.5.6"
    assert "- PiWind 2.5.4 (from S3): success (runtime unknown)" in output["report_path"].read_text()


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.main.download_baseline")
@mock.patch("alpaca.benchmark.main.resolve_stored_versions")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_does_not_republish_a_stored_target(
    mock_model_main, mock_resolve_stored, mock_download_baseline, mock_upload_baseline, tmp_path
):
    """Uploading a baseline straight back to where it was just downloaded from would be
    pointless, and would overwrite it with itself.
    """
    mock_resolve_stored.return_value = {("PiWind", None, "2.5.4")}
    mock_download_baseline.side_effect = lambda bucket, model, test, version, local_directory, config: Path(local_directory)
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "PUBLISH_BASELINE": "True",
    })

    main(config_path)

    assert [(call.args[1], call.args[3]) for call in mock_upload_baseline.call_args_list] == [("PiWind", "2.5.6")]


@mock.patch("alpaca.benchmark.main.download_baseline")
@mock.patch("alpaca.benchmark.main.resolve_stored_versions")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_marks_a_stored_target_failed_when_the_download_fails(
    mock_model_main, mock_resolve_stored, mock_download_baseline, tmp_path
):
    """A broken download shouldn't throw away the targets that did run."""
    mock_resolve_stored.return_value = {("PiWind", None, "2.5.4")}
    mock_download_baseline.side_effect = RuntimeError("no such bucket")
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"], "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
    })

    output = main(config_path)

    assert [r["status"] for r in output["results"]] == ["success", "failed"]


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_publishes_every_version_target_when_configured(mock_model_main, mock_upload_baseline, tmp_path):
    """Test that PUBLISH_BASELINE uploads each successful version target's own results."""
    results_dir = tmp_path / "results"
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "PUBLISH_BASELINE": "True",
        "RESULT_DIRECTORY": str(results_dir),
    })

    main(config_path)

    assert [(call.args[1], call.args[3]) for call in mock_upload_baseline.call_args_list] == [
        ("PiWind", "2.5.6"), ("PiWind", "2.5.4"),
    ]
    assert mock_upload_baseline.call_args_list[0].args[0] == "s3://alpaca-benchmark"


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_publishes_the_finished_report_with_each_baseline(mock_model_main, mock_upload_baseline, tmp_path):
    """The report is written before publishing, so the stored baseline carries the report that produced it."""
    results_dir = tmp_path / "results"
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "PUBLISH_BASELINE": "True",
        "RESULT_DIRECTORY": str(results_dir),
    })
    published_reports = []
    mock_upload_baseline.side_effect = lambda *args: published_reports.append(Path(args[6]).read_text())

    output = main(config_path)

    assert mock_upload_baseline.call_args.args[6] == output["report_path"]
    assert published_reports == [output["report_path"].read_text()]


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_does_not_publish_a_branch_target(mock_model_main, mock_upload_baseline, tmp_path):
    """A baseline is stored under a version, which a branch target hasn't got."""
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6"],
        "OASISLMF_BRANCHES": ["stable/2.5.x"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "PUBLISH_BASELINE": "True",
    })

    main(config_path)

    assert [(call.args[1], call.args[3]) for call in mock_upload_baseline.call_args_list] == [("PiWind", "2.5.6")]


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_does_not_publish_a_failed_target(mock_model_main, mock_upload_baseline, tmp_path):
    mock_model_main.side_effect = [None, RuntimeError("boom")]
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.6", "2.5.4"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "PUBLISH_BASELINE": "True",
    })

    main(config_path)

    assert [(call.args[1], call.args[3]) for call in mock_upload_baseline.call_args_list] == [("PiWind", "2.5.6")]


def test_main_raises_when_publish_baseline_missing_bucket(tmp_path):
    """Test that PUBLISH_BASELINE without BENCHMARK_BUCKET is rejected before any EC2 spend."""
    config_path = _write_config(tmp_path, {"OASISLMF_VERSIONS": ["2.5.4"], "PUBLISH_BASELINE": "True"})

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)


def test_main_raises_when_publish_baseline_has_no_versions(tmp_path):
    """Test that publishing a branch-only benchmark is rejected: there's no version to
    store its baseline under.
    """
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": [],
        "OASISLMF_BRANCHES": ["stable/2.5.x"],
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark",
        "PUBLISH_BASELINE": "True",
    })

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)


def test_main_raises_on_missing_file():
    with pytest.raises(FileNotFoundError):
        main("not/a/real/path.json")


def test_main_raises_on_generic_config_missing_benchmark_keys():
    """The shared tests/config.json fixture has no benchmark-specific keys, so it should fail."""
    with pytest.raises(OasisAlpacaConfigError):
        main(CONFIG_PATH)


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_prints_benchmark_plan(mock_model_main, mock_build_comparison, tmp_path, capsys):
    """Test that main prints the benchmark plan in the documented format."""
    mock_build_comparison.return_value = {"reference": "PiWind 2.3.3", "status": "pass", "comparisons": []}
    config_path = _write_config(tmp_path, {"EXECUTION_MODE": "parallel"})

    main(config_path)

    assert capsys.readouterr().out.startswith(
        "Benchmark configuration loaded\n"
        "\n"
        "Models:\n"
        "- PiWind\n"
        "\n"
        "Targets:\n"
        "- PiWind: OasisLMF 2.3.3\n"
        "- PiWind: OasisLMF 2.4.9\n"
        "\n"
        "Execution mode:\n"
        "parallel\n"
    )


def test_main_raises_on_invalid_execution_mode(tmp_path):
    """Test that an EXECUTION_MODE outside 'parallel'/'sequential' is rejected."""
    config_path = _write_config(tmp_path, {"EXECUTION_MODE": "sideways"})

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)


def _write_tests_config(tmp_path, overrides=None):
    config_path = _write_config(tmp_path, {"TESTS": ["test_1", "test_2"], **(overrides or {})})
    config = json.loads(config_path.read_text())
    del config["PATH_TO_OASISLMF_JSON"]
    config_path.write_text(json.dumps(config))
    return config_path


def test_main_raises_without_path_to_oasislmf_json_or_tests(tmp_path):
    """A target with neither key has no model config to run."""
    config_path = _write_config(tmp_path)
    config = json.loads(config_path.read_text())
    del config["PATH_TO_OASISLMF_JSON"]
    config_path.write_text(json.dumps(config))

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)


def test_main_raises_with_both_path_to_oasislmf_json_and_tests(tmp_path):
    config_path = _write_config(tmp_path, {"TESTS": ["test_1"]})

    with pytest.raises(OasisAlpacaConfigError):
        main(config_path)


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_every_test_as_its_own_model_run(mock_model_main, mock_build_comparison, tmp_path):
    """Each test at each version is an ordinary model run, on its own instance."""
    mock_build_comparison.return_value = {"reference": "PiWind test_1 2.3.3", "status": "pass", "comparisons": []}
    config_path = _write_tests_config(tmp_path)

    output = main(config_path)

    assert mock_model_main.call_count == 4
    assert [
        (call.args[0]["PATH_TO_OASISLMF_JSON"], call.args[0]["OASISLMF_VERSION"])
        for call in mock_model_main.call_args_list
    ] == [
        ("tests/test_1/oasislmf.json", "2.3.3"), ("tests/test_1/oasislmf.json", "2.4.9"),
        ("tests/test_2/oasislmf.json", "2.3.3"), ("tests/test_2/oasislmf.json", "2.4.9"),
    ]
    assert [(result["test"], result["version"]) for result in output["results"]] == [
        ("test_1", "2.3.3"), ("test_1", "2.4.9"), ("test_2", "2.3.3"), ("test_2", "2.4.9"),
    ]


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_never_compares_one_test_against_another(mock_model_main, mock_build_comparison, tmp_path):
    """Two tests of one model run different event sets, so each gets its own comparison."""
    mock_build_comparison.side_effect = lambda reference, targets, tolerance: {
        "reference": reference[0], "status": "pass",
        "comparisons": [{"target": name, "status": "pass", "different_files": []} for name, _ in targets],
    }
    config_path = _write_tests_config(tmp_path)

    output = main(config_path)

    assert [group["group"] for group in output["comparison"]] == ["PiWind test_1", "PiWind test_2"]
    for name in ("PiWind test_1", "PiWind test_2"):
        report = _group_for(output, name)["report"]
        assert report["reference"].startswith(name)
        assert all(comparison["target"].startswith(name) for comparison in report["comparisons"])


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_publishes_each_test_under_its_own_baseline(mock_model_main, mock_upload_baseline, tmp_path):
    config_path = _write_tests_config(tmp_path, {
        "OASISLMF_VERSIONS": ["2.5.7"], "BENCHMARK_BUCKET": "s3://alpaca-benchmark", "PUBLISH_BASELINE": True,
    })

    main(config_path)

    assert [call.args[1:4] for call in mock_upload_baseline.call_args_list] == [
        ("PiWind", "test_1", "2.5.7"), ("PiWind", "test_2", "2.5.7"),
    ]


@mock.patch("alpaca.benchmark.main.build_comparison_reports")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_writes_report_file_alongside_result_directories(mock_model_main, mock_build_comparison, tmp_path):
    """Test that main saves the printed report to a file next to the targets' results,
    so it's still available for review after the terminal output has scrolled away.
    """
    mock_build_comparison.return_value = {"reference": "PiWind 2.3.3", "status": "pass", "comparisons": []}
    results_dir = tmp_path / "results"
    config_path = _write_config(tmp_path, {"RESULT_DIRECTORY": str(results_dir)})

    output = main(config_path)

    report_path = output["report_path"]
    assert report_path == results_dir / "benchmark_report.txt"
    assert "Benchmark Report" in report_path.read_text()


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_report_includes_timing_table_when_targets_succeed(mock_model_main, tmp_path, capsys):
    """Test that the report includes a step-by-step timing table sourced from each
    target's result.txt, not just the pass/fail output comparison.
    """
    results_dir = tmp_path / "results"

    def make_result_file(target, seconds):
        result_file = results_dir / target / "losses-x" / "runs" / "result.txt"
        result_file.parent.mkdir(parents=True)
        result_file.write_text(f"COMPLETED: oasislmf.manager.interface in {seconds}s\n")
        _write_output_files(results_dir / target, {"summary.csv": "a,b\n1,2\n"})

    make_result_file("PiWind-2.3.3", "210.50")
    make_result_file("PiWind-2.4.9", "165.75")
    config_path = _write_config(tmp_path, {"RESULT_DIRECTORY": str(results_dir)})

    output = main(config_path)

    report_text = output["report_path"].read_text()
    header = [line for line in report_text.splitlines() if line.startswith("Step ") and "PiWind" in line][0]
    assert header.index("PiWind 2.4.9") < header.index("PiWind 2.3.3")
    assert "oasislmf.manager.interface" in report_text
    assert "165.75" in report_text
    assert "210.50 (+27.0%)" in report_text
    assert capsys.readouterr().out.count("Step timings") == 1


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_saves_a_plain_text_report_and_prints_a_coloured_one(mock_model_main, tmp_path, capsys, in_green):
    """The terminal gets the quickest run and step highlighted; the saved report is read as
    text, so it must stay free of colour codes.
    """
    results_dir = tmp_path / "results"
    for target, seconds in [("PiWind-2.3.3", "210.50"), ("PiWind-2.4.9", "165.75")]:
        result_file = results_dir / target / "losses-x" / "result.txt"
        result_file.parent.mkdir(parents=True)
        result_file.write_text(f"COMPLETED: oasislmf.manager.interface in {seconds}s\n")
        _write_output_files(results_dir / target, {"summary.csv": "a,b\n1,2\n"})
    config_path = _write_config(tmp_path, {"RESULT_DIRECTORY": str(results_dir)})

    output = main(config_path)

    assert in_green(capsys.readouterr().out) == ["- PiWind 2.4.9: success (166s)", "165.75"]
    assert "\x1b" not in output["report_path"].read_text()


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_report_notes_comparison_skipped_when_a_target_failed(mock_model_main, tmp_path):
    """Test that the saved report explains why comparison/timing sections are absent,
    rather than silently omitting them.
    """
    mock_model_main.side_effect = [None, RuntimeError("boom")]
    config_path = _write_config(tmp_path)

    output = main(config_path)

    report_text = output["report_path"].read_text()
    assert "Output comparison skipped" in report_text
    assert "Timing comparison" not in report_text


@mock_aws
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_the_test_version_even_when_both_versions_are_stored(mock_model_main, tmp_path, capsys):
    """With OASISLMF_VERSIONS, two stored versions would mean nothing runs at all; the test
    version runs live regardless, and is compared against the stored baseline.
    """
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="alpaca-benchmark")
    published = tmp_path / "published"
    _write_output_files(published, {"summary.csv": "a,b\n1,2\n"})
    for version in ("2.5.7", "2.5.8"):
        upload_baseline("s3://alpaca-benchmark", "PiWind", None, version, published, {"AWS_REGION": "us-east-1"})
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.5.8", {"summary.csv": "a,b\n1,2\n"})
    config_path = _write_config(tmp_path, {
        "AWS_REGION": "us-east-1", "BENCHMARK_BUCKET": "s3://alpaca-benchmark", "RESULT_DIRECTORY": str(results_dir),
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.7", "OASISLMF_TEST_VERSION": "2.5.8",
    })

    output = main(config_path)

    assert [call.args[0]["OASISLMF_VERSION"] for call in mock_model_main.call_args_list] == ["2.5.8"]
    assert [run_name(r) for r in output["results"]] == ["PiWind 2.5.7 (baseline, from S3)", "PiWind 2.5.8"]
    assert _group_for(output, "PiWind")["report"]["status"] == "pass"


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_raises_on_half_a_version_pair_before_running_anything(mock_model_main, tmp_path):
    config_path = _write_config(tmp_path, {"OASISLMF_VERSIONS": [], "OASISLMF_TEST_VERSION": "2.5.8"})

    with pytest.raises(OasisAlpacaConfigError, match="must be set together"):
        main(config_path)
    mock_model_main.assert_not_called()


def _pair_config(tmp_path, results_dir, overrides=None):
    return _write_config(tmp_path, {
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.7", "OASISLMF_TEST_VERSION": "2.5.8",
        "RESULT_DIRECTORY": str(results_dir), **(overrides or {}),
    })


def _fake_run(results_dir, runtimes, outputs=None):
    """Stand in for model_main: write each version's output and result.txt like a real run."""
    def run(run_config):
        version = run_config.get("OASISLMF_VERSION") or run_config.get("OASISLMF_BRANCH")
        directory = Path(run_config["RESULT_DIRECTORY"])
        _write_output_files(directory, {"summary.csv": (outputs or {}).get(version, "a,b\n1,2\n")})
        (directory / "result.txt").write_text(f"COMPLETED: oasislmf.manager.interface in {runtimes[version]}s\n")
    return run


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_compares_against_the_baseline_even_when_the_test_version_is_faster(mock_model_main, tmp_path, capsys):
    results_dir = tmp_path / "results"
    mock_model_main.side_effect = _fake_run(results_dir, {"2.5.7": 200, "2.5.8": 150})

    output = main(_pair_config(tmp_path, results_dir))

    group = _group_for(output, "PiWind")
    assert group["report"]["reference"] == "PiWind 2.5.7 (baseline)"
    assert [c["target"] for c in group["report"]["comparisons"]] == ["PiWind 2.5.8"]
    report_text = output["report_path"].read_text()
    assert "- PiWind 2.5.8: success (150s, -25.0% vs baseline)" in report_text
    assert "Output comparison against PiWind 2.5.7 (baseline):" in report_text


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_still_uses_the_fastest_as_reference_without_a_baseline(mock_model_main, tmp_path):
    results_dir = tmp_path / "results"
    mock_model_main.side_effect = _fake_run(results_dir, {"2.5.7": 200, "2.5.8": 150})

    output = main(_write_config(tmp_path, {"OASISLMF_VERSIONS": ["2.5.7", "2.5.8"], "RESULT_DIRECTORY": str(results_dir)}))

    assert _group_for(output, "PiWind")["report"]["reference"] == "PiWind 2.5.8"


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_skips_comparison_when_the_baseline_fails(mock_model_main, tmp_path):
    """Comparing the test version against anything but the baseline would answer the wrong question."""
    results_dir = tmp_path / "results"
    succeed = _fake_run(results_dir, {"2.5.8": 150, "main": 160})

    def run(run_config):
        if run_config.get("OASISLMF_VERSION") == "2.5.7":
            raise RuntimeError("baseline broke")
        succeed(run_config)

    mock_model_main.side_effect = run

    output = main(_pair_config(tmp_path, results_dir, {"OASISLMF_BRANCHES": ["main"]}))

    group = _group_for(output, "PiWind")
    assert group["report"] is None
    assert group["skip_reason"] == "the baseline, PiWind 2.5.7 (baseline), didn't succeed, so there's nothing to compare against"


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_flags_a_run_that_is_not_like_for_like_with_the_baseline(mock_model_main, tmp_path):
    results_dir = tmp_path / "results"
    fake = _fake_run(results_dir, {"2.5.7": 200, "2.5.8": 150})

    def run(run_config):
        fake(run_config)
        model_settings = "a" * 64 if run_config["OASISLMF_VERSION"] == "2.5.7" else "b" * 64
        (Path(run_config["RESULT_DIRECTORY"]) / "input_checksums.json").write_text(json.dumps({
            "oasislmf_json": {"path": "oasislmf.json", "sha256": "c" * 64},
            "model_settings_json": {"path": "meta-data/model_settings.json", "sha256": model_settings},
        }))

    mock_model_main.side_effect = run

    output = main(_pair_config(tmp_path, results_dir))

    assert _group_for(output, "PiWind")["manifest_notes"] == {
        "PiWind 2.5.8": ["model settings changed (meta-data/model_settings.json)"],
    }
    assert "- PiWind 2.5.8: not like for like" in output["report_path"].read_text()


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_reports_why_a_run_failed(mock_model_main, tmp_path):
    results_dir = tmp_path / "results"
    succeed = _fake_run(results_dir, {"2.5.7": 200})

    def run(run_config):
        if run_config["OASISLMF_VERSION"] == "2.5.8":
            raise OasisAlpacaError("Command failed: oasislmf model run\nOdsException: Invalid model_settings file or file path")
        succeed(run_config)

    mock_model_main.side_effect = run

    output = main(_pair_config(tmp_path, results_dir))

    report_text = output["report_path"].read_text()
    assert "Failed runs:\n- PiWind 2.5.8: failed during model run" in report_text
    assert "    OdsException: Invalid model_settings file or file path" in report_text
    assert f"    details: {results_dir / 'PiWind-2.5.8' / 'failure.txt'}" in report_text
    assert benchmark_failed(output)


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_passes_when_every_run_worked_and_outputs_match(mock_model_main, tmp_path):
    results_dir = tmp_path / "results"
    mock_model_main.side_effect = _fake_run(results_dir, {"2.5.7": 200, "2.5.8": 150})

    assert not benchmark_failed(main(_pair_config(tmp_path, results_dir)))


def test_main_rejects_an_unknown_tests_per_instance_before_running_anything(tmp_path):
    config_path = _write_config(tmp_path, {"TESTS_PER_INSTANCE": "together"})

    with pytest.raises(OasisAlpacaConfigError, match="TESTS_PER_INSTANCE"):
        main(config_path)


@mock.patch("alpaca.benchmark.executor.RemoteController")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_shared_tests_on_one_instance_per_version(mock_model_main, mock_controller, tmp_path, capsys):
    config_path = _write_config(tmp_path, {
        "PATH_TO_OASISLMF_JSON": "", "TESTS": ["test_1", "test_2", "test_3"], "TESTS_PER_INSTANCE": "shared",
        "OASISLMF_VERSIONS": ["2.5.7", "2.5.8"],
    })

    output = main(config_path)

    assert mock_controller.call_count == 2
    mock_model_main.assert_not_called()
    assert len(output["results"]) == 6
    assert "EC2 instances:\n2 (tests share an instance per version)" in capsys.readouterr().out


@mock_aws
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_compares_against_the_baseline_as_of_a_date(mock_model_main, tmp_path, capsys):
    """The baseline published on 6 October was replaced on 14 October; BASELINE_AS_OF picks the
    6 October one back out of its history, and the plan and report say which it was.
    """
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="alpaca-benchmark")
    for day, content in ((6, "a,b\n1,2\n"), (14, "a,b\n9,9\n")):
        published = tmp_path / f"published-{day}"
        _write_output_files(published, {"summary.csv": content})
        with mock.patch("alpaca.benchmark.s3_baseline.datetime") as fake_datetime:
            fake_datetime.now.return_value = datetime(2026, 10, day, 14, 12, tzinfo=timezone.utc)
            fake_datetime.fromisoformat = datetime.fromisoformat
            upload_baseline("s3://alpaca-benchmark", "PiWind", None, "2.5.7", published, {"AWS_REGION": "us-east-1"})
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.5.8", {"summary.csv": "a,b\n1,2\n"})
    config_path = _write_config(tmp_path, {
        "AWS_REGION": "us-east-1", "BENCHMARK_BUCKET": "s3://alpaca-benchmark", "RESULT_DIRECTORY": str(results_dir),
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.7", "OASISLMF_TEST_VERSION": "2.5.8",
        "BASELINE_AS_OF": "2026-10-08",
    })

    output = main(config_path)

    assert [call.args[0]["OASISLMF_VERSION"] for call in mock_model_main.call_args_list] == ["2.5.8"]
    assert [run_name(r) for r in output["results"]] == ["PiWind 2.5.7 (baseline, from S3, 2026-10-06)", "PiWind 2.5.8"]
    assert _group_for(output, "PiWind")["report"]["status"] == "pass"
    assert "- PiWind: OasisLMF 2.5.7 (baseline, from S3, published 2026-10-06 14:12 UTC)" in capsys.readouterr().out


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_raises_on_baseline_as_of_without_a_version_pair_before_running_anything(mock_model_main, tmp_path):
    config_path = _write_config(tmp_path, {"BENCHMARK_BUCKET": "s3://alpaca-benchmark", "BASELINE_AS_OF": "2026-10-08"})

    with pytest.raises(OasisAlpacaConfigError, match="requires OASISLMF_BASELINE_VERSION"):
        main(config_path)
    mock_model_main.assert_not_called()


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_runs_the_latest_release_as_the_test_version(mock_model_main, tmp_path, capsys):
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.8", "OASISLMF_TEST_VERSION": "latest",
    })

    with mock.patch("alpaca.benchmark.releases._pypi_project", return_value={"info": {"version": "2.5.9"}}):
        output = main(config_path)

    assert [call.args[0]["OASISLMF_VERSION"] for call in mock_model_main.call_args_list] == ["2.5.8", "2.5.9"]
    assert [r["version"] for r in output["results"]] == ["2.5.8", "2.5.9"]
    assert "- PiWind: OasisLMF 2.5.9" in capsys.readouterr().out


@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_compares_the_latest_release_with_the_previous_one(mock_model_main, tmp_path):
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "previous", "OASISLMF_TEST_VERSION": "latest",
    })
    project = {"info": {"version": "2.5.9"}, "releases": {"2.5.8": [{"yanked": False}], "2.5.9": [{"yanked": False}]}}

    with mock.patch("alpaca.benchmark.releases._pypi_project", return_value=project):
        output = main(config_path)

    assert [call.args[0]["OASISLMF_VERSION"] for call in mock_model_main.call_args_list] == ["2.5.8", "2.5.9"]
    assert [run_name(r) for r in output["results"]] == ["PiWind 2.5.8 (baseline)", "PiWind 2.5.9"]


@mock_aws
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_publishes_only_the_test_version_and_reuses_the_stored_baseline(mock_model_main, tmp_path):
    """The release-to-release run: the stored 2.5.7 baseline is reused, 2.5.8 runs live, and only
    2.5.8 is published, so the next release can be compared against it without running it again.
    """
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="alpaca-benchmark")
    published = tmp_path / "published"
    _write_output_files(published, {"summary.csv": "a,b\n1,2\n"})
    upload_baseline("s3://alpaca-benchmark", "PiWind", None, "2.5.7", published, {"AWS_REGION": "us-east-1"})
    results_dir = tmp_path / "results"
    _write_output_files(results_dir / "PiWind-2.5.8", {"summary.csv": "a,b\n1,3\n"})
    config_path = _write_config(tmp_path, {
        "AWS_REGION": "us-east-1", "BENCHMARK_BUCKET": "s3://alpaca-benchmark", "RESULT_DIRECTORY": str(results_dir),
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.7", "OASISLMF_TEST_VERSION": "2.5.8",
        "PUBLISH_TEST_VERSION": True,
    })

    output = main(config_path)

    client = boto3.client("s3", region_name="us-east-1")
    keys = sorted(obj["Key"] for obj in client.list_objects_v2(Bucket="alpaca-benchmark")["Contents"])
    assert [call.args[0]["OASISLMF_VERSION"] for call in mock_model_main.call_args_list] == ["2.5.8"]
    assert _group_for(output, "PiWind")["report"]["status"] != "pass"
    assert client.get_object(Bucket="alpaca-benchmark", Key="PiWind/2.5.8/output/summary.csv")["Body"].read() == b"a,b\n1,3\n"
    assert "PiWind/2.5.8/benchmark_report.txt" in keys
    assert not any(key.startswith("PiWind/2.5.7/history/") for key in keys)


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_publishes_the_test_version_of_every_test_but_never_a_branch(mock_model_main, mock_upload_baseline, tmp_path):
    config_path = _write_tests_config(tmp_path, {
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.7", "OASISLMF_TEST_VERSION": "2.5.8",
        "OASISLMF_BRANCHES": ["release-candidate"], "BENCHMARK_BUCKET": "s3://alpaca-benchmark", "PUBLISH_TEST_VERSION": True,
    })

    with mock.patch("alpaca.benchmark.main.resolve_stored_versions", return_value=set()):
        main(config_path)

    assert [call.args[1:4] for call in mock_upload_baseline.call_args_list] == [
        ("PiWind", "test_1", "2.5.8"), ("PiWind", "test_2", "2.5.8"),
    ]


@mock.patch("alpaca.benchmark.main.upload_baseline")
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_does_not_publish_a_failed_test_version_run(mock_model_main, mock_upload_baseline, tmp_path):
    mock_model_main.side_effect = [None, RuntimeError("boom")]
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.7", "OASISLMF_TEST_VERSION": "2.5.8",
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark", "PUBLISH_TEST_VERSION": True,
    })

    with mock.patch("alpaca.benchmark.main.resolve_stored_versions", return_value=set()):
        main(config_path)

    mock_upload_baseline.assert_not_called()


@pytest.mark.parametrize("overrides, message", [
    ({"BENCHMARK_BUCKET": ""}, "PUBLISH_TEST_VERSION requires BENCHMARK_BUCKET"),
    ({"OASISLMF_BASELINE_VERSION": "", "OASISLMF_TEST_VERSION": "", "OASISLMF_VERSIONS": ["2.5.7"]},
     "PUBLISH_TEST_VERSION requires OASISLMF_BASELINE_VERSION and OASISLMF_TEST_VERSION"),
    ({"PUBLISH_BASELINE": True}, "Set either PUBLISH_BASELINE or PUBLISH_TEST_VERSION, not both"),
])
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_rejects_publish_test_version_it_cannot_honour_before_running_anything(mock_model_main, tmp_path, overrides, message):
    config_path = _write_config(tmp_path, {
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.7", "OASISLMF_TEST_VERSION": "2.5.8",
        "BENCHMARK_BUCKET": "s3://alpaca-benchmark", "PUBLISH_TEST_VERSION": True, **overrides,
    })

    with pytest.raises(OasisAlpacaConfigError, match=message):
        main(config_path)
    mock_model_main.assert_not_called()


@mock_aws
@mock.patch("alpaca.benchmark.executor.model_main")
def test_main_compares_memory_against_a_stored_baseline_and_publishes_the_test_versions(mock_model_main, tmp_path):
    memory_csv = "timestamp,total_kib,used_kib,swap_used_kib,oom_kills\n1.0,16000000,{},0,0\n"
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="alpaca-benchmark")
    published = tmp_path / "published"
    _write_output_files(published, {"summary.csv": "a,b\n1,2\n"})
    (published / "memory.csv").write_text(memory_csv.format(8000000))
    upload_baseline("s3://alpaca-benchmark", "PiWind", None, "2.5.7", published, {"AWS_REGION": "us-east-1"})

    def run(run_config):
        _write_output_files(run_config["RESULT_DIRECTORY"], {"summary.csv": "a,b\n1,2\n"})
        Path(run_config["RESULT_DIRECTORY"], "memory.csv").write_text(memory_csv.format(9000000))
    mock_model_main.side_effect = run
    config_path = _write_config(tmp_path, {
        "AWS_REGION": "us-east-1", "BENCHMARK_BUCKET": "s3://alpaca-benchmark", "RESULT_DIRECTORY": str(tmp_path / "results"),
        "OASISLMF_VERSIONS": [], "OASISLMF_BASELINE_VERSION": "2.5.7", "OASISLMF_TEST_VERSION": "2.5.8",
        "PUBLISH_TEST_VERSION": True,
    })

    output = main(config_path)

    report_text = output["report_path"].read_text()
    assert "- PiWind 2.5.7 (baseline, from S3): success (runtime unknown; peak memory 7.6 GiB of 15.3 GiB)" in report_text
    assert "peak memory 8.6 GiB of 15.3 GiB, +12.5% vs baseline)" in report_text
    stored = boto3.client("s3", region_name="us-east-1").get_object(
        Bucket="alpaca-benchmark", Key="PiWind/2.5.8/performance/memory.csv")["Body"].read().decode()
    assert stored == memory_csv.format(9000000)
