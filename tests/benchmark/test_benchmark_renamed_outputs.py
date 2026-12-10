"""An OasisLMF release that renames or replaces an output file passes, with the file changes listed.

OasisLMF 2.5.10 stopped writing ri_inuring_priority_output_levels.json and wrote
reins_output_levels_summary.json instead; every loss file still matched 2.5.9, so the run is a
pass that's worth a note, not a failure.
"""
from alpaca.benchmark.comparison import (
    build_comparison_report, build_comparison_reports, classify_output_dirs, compare_output_dirs,
    files_changed, format_comparison_report, format_comparison_reports
)
from alpaca.benchmark.main import benchmark_failed, main
from pathlib import Path
from unittest import mock

import json


PIWIND = "https://github.com/OasisLMF/OasisPiWind"
OLD_FILE, NEW_FILE = "ri_inuring_priority_output_levels.json", "reins_output_levels_summary.json"
LOSSES = {"gul_S1_eltcalc.csv": "event_id,loss\n1,10.5\n", "il_S1_eltcalc.csv": "event_id,loss\n1,7.25\n"}


def _write(directory, files):
    directory.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (directory / name).write_text(content)


def _old_and_new(tmp_path, new_losses=None):
    """A 2.5.9-style output dir and a 2.5.10-style one, with the losses changed if new_losses is given."""
    _write(tmp_path / "old" / "output", {**LOSSES, OLD_FILE: '{"1": 1}'})
    _write(tmp_path / "new" / "output", {**(new_losses or LOSSES), NEW_FILE: '{"IP1": {"inuring_priority": 1}}'})
    return tmp_path / "old", tmp_path / "new"


# --- comparison -------------------------------------------------------------------------------

def test_classify_output_dirs_keeps_changed_file_names_apart_from_changed_content(tmp_path):
    old, new = _old_and_new(tmp_path, {**LOSSES, "il_S1_eltcalc.csv": "event_id,loss\n1,9.0\n"})

    assert classify_output_dirs(old / "output", new / "output") == {
        "different_files": ["il_S1_eltcalc.csv"],
        "only_in_reference": [OLD_FILE],
        "only_in_target": [NEW_FILE],
        "matching_files": 1,
    }


def test_compare_output_dirs_still_lists_every_difference_together(tmp_path):
    old, new = _old_and_new(tmp_path, {**LOSSES, "il_S1_eltcalc.csv": "event_id,loss\n1,9.0\n"})

    assert compare_output_dirs(old / "output", new / "output") == ["il_S1_eltcalc.csv", NEW_FILE, OLD_FILE]


def test_a_renamed_file_passes_when_every_shared_file_matches(tmp_path):
    report = build_comparison_report(*_old_and_new(tmp_path))

    assert report["status"] == "pass"
    assert report["only_in_reference"] == [OLD_FILE]
    assert report["only_in_target"] == [NEW_FILE]
    assert report["matching_files"] == 2
    assert files_changed(report)


def test_a_renamed_file_does_not_hide_changed_numbers(tmp_path):
    report = build_comparison_report(*_old_and_new(tmp_path, {**LOSSES, "gul_S1_eltcalc.csv": "event_id,loss\n1,99\n"}))

    assert report["status"] == "fail"
    assert report["different_files"] == ["gul_S1_eltcalc.csv"]


def test_runs_with_no_file_in_common_fail(tmp_path):
    _write(tmp_path / "old" / "output", {"a.csv": "x\n1\n"})
    _write(tmp_path / "new" / "output", {"b.csv": "x\n1\n"})

    assert build_comparison_report(tmp_path / "old", tmp_path / "new")["status"] == "fail"


def test_two_empty_output_dirs_still_pass(tmp_path):
    (tmp_path / "old" / "output").mkdir(parents=True)
    (tmp_path / "new" / "output").mkdir(parents=True)

    report = build_comparison_report(tmp_path / "old", tmp_path / "new")

    assert report["status"] == "pass"
    assert not files_changed(report)


def test_files_changed_is_false_for_a_report_without_the_file_lists():
    assert not files_changed({"status": "fail", "different_files": ["a.csv"]})


def test_format_a_pass_with_changed_file_names():
    report = {"status": "pass", "different_files": [], "only_in_reference": [OLD_FILE],
              "only_in_target": [NEW_FILE], "matching_files": 31}

    assert format_comparison_report(report) == (
        "PASS:\n"
        "All 31 output files both runs wrote match\n"
        "Output files changed (an OasisLMF release can rename or replace a file):\n"
        f"- no longer written: {OLD_FILE}\n"
        f"- new: {NEW_FILE}"
    )


def test_format_a_pass_with_one_matching_file_says_file():
    report = {"status": "pass", "different_files": [], "only_in_reference": [], "only_in_target": [NEW_FILE],
              "matching_files": 1}

    assert format_comparison_report(report).splitlines()[1] == "All 1 output file both runs wrote match"


def test_format_a_fail_lists_the_changed_file_names_after_the_different_ones():
    report = {"status": "fail", "different_files": ["gul_S1_eltcalc.csv"], "only_in_reference": [OLD_FILE],
              "only_in_target": [], "matching_files": 30}

    assert format_comparison_report(report) == (
        "FAIL:\n"
        "Files different:\n"
        "- gul_S1_eltcalc.csv\n"
        "Output files changed (an OasisLMF release can rename or replace a file):\n"
        f"- no longer written: {OLD_FILE}"
    )


def test_a_pass_without_file_changes_reads_as_before(tmp_path):
    _write(tmp_path / "old" / "output", LOSSES)
    _write(tmp_path / "new" / "output", LOSSES)

    report = build_comparison_reports(("PiWind 2.5.9", tmp_path / "old"), [("PiWind 2.5.10", tmp_path / "new")])

    assert format_comparison_reports(report) == (
        "Output comparison against PiWind 2.5.9:\n\nPiWind 2.5.10:\nPASS:\nOutputs identical"
    )


# --- whole benchmark --------------------------------------------------------------------------

def _write_run(directory, seconds, files):
    directory = Path(directory)
    _write(directory / "losses-20261126000000" / "output", files)
    (directory / "result.txt").write_text(f"COMPLETED: oasislmf.manager.interface in {seconds}s\n")


def _write_config(tmp_path, **overrides):
    config = {
        "AMI_ID": "id", "SECURITY_GROUP_ID": "group", "SUBNET_ID": "subnet", "IAM_INSTANCE_PROFILE": "profile",
        "REPO_LOCATIONS": [PIWIND], "PATH_TO_OASISLMF_JSON": "./oasislmf.json", "EXECUTION_MODE": "sequential",
        "RESULT_DIRECTORY": str(tmp_path / "runs"), "OASISLMF_VERSIONS": [],
        "OASISLMF_BASELINE_VERSION": "2.5.9", "OASISLMF_TEST_VERSION": "2.5.10", **overrides,
    }
    path = tmp_path / "benchmark.json"
    path.write_text(json.dumps(config))
    return path


def _run(tmp_path, files_for, **overrides):
    """Run main with every instance mocked; files_for(version, repeat) gives each run's output files.

    A single run goes through model_main and a repeated one downloads each repeat, so both write the files.
    """
    controller = mock.MagicMock()

    def download_results(from_path, to_path):
        version = "2.5.9" if "2.5.9" in to_path else "2.5.10"
        repeat = int(Path(to_path).name) if "repeats" in Path(to_path).parts else 1
        _write_run(to_path, 400, files_for(version, repeat))

    def model_main(run_config):
        download_results(None, run_config["RESULT_DIRECTORY"])

    controller.download_results.side_effect = download_results
    remote_controller = mock.MagicMock()
    remote_controller.return_value.__enter__.return_value = controller
    with mock.patch("alpaca.benchmark.executor.model_main", side_effect=model_main), \
            mock.patch("alpaca.benchmark.executor.RemoteController", remote_controller):
        return main(_write_config(tmp_path, **overrides))


def test_a_release_that_renames_a_file_passes_the_benchmark_and_says_so(tmp_path, capsys):
    output = _run(tmp_path, lambda version, repeat: {**LOSSES, (OLD_FILE if version == "2.5.9" else NEW_FILE): "{}"})

    printed = capsys.readouterr().out
    assert not benchmark_failed(output)
    assert "PiWind 2.5.10:\nPASS:\nAll 2 output files both runs wrote match\nOutput files changed" in printed
    assert f"- no longer written: {OLD_FILE}\n- new: {NEW_FILE}" in printed


def test_repeats_of_one_version_still_have_to_write_the_same_files(tmp_path):
    def files_for(version, repeat):
        return {**LOSSES, NEW_FILE: "{}"} if repeat == 2 else LOSSES

    output = _run(tmp_path, files_for, REPEATS=2)

    assert [result["repeat_output_differences"] for result in output["results"]] == [["repeat 2"], ["repeat 2"]]
    assert benchmark_failed(output)
