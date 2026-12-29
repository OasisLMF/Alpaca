from alpaca.benchmark.utils import (
    REQUIRED_CONFIG_BENCHMARK, OPTIONAL_CONFIG_BENCHMARK, validate_repeats, validate_rerun_threshold, validate_tests_config,
    validate_tests_per_instance, validate_version_pair_config
)
from alpaca.benchmark.scripts import (
    LIVE_SOURCE, STORED_SOURCE, build_benchmark_plan, build_benchmark_targets, format_benchmark_plan, group_name
)
from alpaca.benchmark.executor import run_benchmark_targets
from alpaca.benchmark.failure import describe_failure
from alpaca.benchmark.manifest import manifest_differences, read_manifest
from alpaca.benchmark.memory import summarise_repeat_memory
from alpaca.benchmark.comparison import build_comparison_reports, files_changed, resolve_relative_tolerance
from alpaca.benchmark.releases import resolve_latest_versions
from alpaca.benchmark.report import build_report_text, run_name, write_report
from alpaca.benchmark.s3_baseline import (
    download_baseline, resolve_baseline_snapshots, resolve_stored_versions, upload_baseline, validate_baseline_as_of,
    validate_s3_baseline_config
)
from alpaca.benchmark.timing import (
    MODEL_RUNTIME_STEP, fastest_result, repeat_directories, resolve_repeat_timings, sort_results_by_speed
)
from alpaca.config import load_config, validate_disk_config, validate_s3_config
from alpaca.exceptions import OasisAlpacaError
from pathlib import Path

import logging

logger = logging.getLogger(__name__)


def main(config_file):
    """Load and validate a benchmark configuration, run its targets and report on them.

    Every combination of REPO_LOCATIONS, TESTS (when set) and OASISLMF_VERSIONS/
    OASISLMF_BRANCHES is a target, and all of them are peers: there's no designated baseline.
    Each one runs as an ordinary 'alpaca model' run on its own EC2 instance (reusing
    alpaca.model.main.main for its EC2 lifecycle) unless its model, test and version already
    have a stored baseline in BENCHMARK_BUCKET, in which case that is downloaded instead of
    paying for the run again. With BASELINE_AS_OF set, the OASISLMF_BASELINE_VERSION baseline
    downloaded is the one that was current at that date, from the baseline's history when it's
    since been replaced (see alpaca.benchmark.s3_baseline.resolve_baseline_snapshots). A
    version given as 'latest' is the newest OasisLMF release on PyPI (see
    alpaca.benchmark.releases.resolve_latest_versions).

    Comparison (both timing and output) is scoped per group, i.e. per model and test (see
    alpaca.benchmark.scripts.group_name): within a group's own targets, the fastest becomes
    the reference the rest are timed and diffed against, but two different models, or two
    different tests of one model, are never compared against each other, since they're
    expected to produce different output and take different amounts of time - that's not a
    regression, just a different thing. A combined report (per-target status/runtime, then
    one section per group with its own timing comparison and output diff, or why either was
    skipped) is printed and saved alongside the result directories.

    Args:
        config_file: Path to the JSON configuration file for the benchmark run.

    Returns:
        dict: 'results' (one dict per target, in target order, see
            alpaca.benchmark.executor._run_target), 'comparison' (list[dict], one
            {'group', 'report', 'skip_reason'} entry per distinct model and test - see
            _compare_targets) and 'report_path' (where the combined report was written).
    """
    config = load_config(config_file, REQUIRED_CONFIG_BENCHMARK, OPTIONAL_CONFIG_BENCHMARK)
    resolve_latest_versions(config)
    relative_tolerance = resolve_relative_tolerance(config)
    validate_s3_baseline_config(config)
    validate_baseline_as_of(config)
    validate_tests_config(config)
    validate_version_pair_config(config)
    validate_disk_config(config)
    validate_s3_config(config)
    tests_per_instance = validate_tests_per_instance(config)
    repeats = validate_repeats(config)
    rerun_threshold = validate_rerun_threshold(config)

    snapshots = resolve_baseline_snapshots(config)
    targets = build_benchmark_targets(config, resolve_stored_versions(config) | set(snapshots))
    for target in targets:
        target["snapshot"] = snapshots.get((target["model"], target["test"], target["run_config"].get("OASISLMF_VERSION")))
    plan = build_benchmark_plan(config, targets, tests_per_instance, repeats)
    print(format_benchmark_plan(plan))

    results = _resolve_targets(config, targets, plan["execution_mode"], tests_per_instance, repeats, rerun_threshold)
    _mark_results(config, targets, results)
    _check_repeat_outputs(targets, results, relative_tolerance)
    comparison_groups = _compare_targets(targets, results, relative_tolerance)

    print(build_report_text(results, comparison_groups, colour=True))
    report_text = build_report_text(results, comparison_groups)
    result_directory = Path(targets[0]["run_config"]["RESULT_DIRECTORY"]).parent
    report_path = write_report(report_text, result_directory)
    logger.info(f"Benchmark report written to {report_path}")
    if config.get("PUBLISH_BASELINE", False):
        _publish_baselines(config, targets, results, report_path)
    elif config.get("PUBLISH_TEST_VERSION", False):
        _publish_baselines(config, targets, results, report_path, only_version=config["OASISLMF_TEST_VERSION"])

    return {"results": results, "comparison": comparison_groups, "report_path": report_path}


def _resolve_targets(config, targets, execution_mode, tests_per_instance="separate", repeats=1, rerun_threshold=0.0):
    """Produce a result for every target, downloading the stored ones and then running the live ones.

    The stored baselines come first, so each live run knows its baseline's time while its
    instance is still up and can be rerun there when it's far off (see _set_rerun_baselines).

    Args:
        config: Validated benchmark configuration dictionary.
        targets: List of targets as returned by build_benchmark_targets.
        execution_mode: 'parallel' or 'sequential', see run_benchmark_targets.
        tests_per_instance: 'separate' or 'shared', see run_benchmark_targets.
        repeats: How many times each live target runs, see run_benchmark_targets.
        rerun_threshold: RERUN_THRESHOLD, see validate_rerun_threshold.

    Returns:
        list[dict]: One result per target, in targets order, so a caller can pair the two up
            by position.
    """
    results = {}
    for target in targets:
        if target["source"] == STORED_SOURCE:
            results[target["label"]] = _download_stored_target(config, target)

    live_targets = [target for target in targets if target["source"] == LIVE_SOURCE]
    if repeats == 1 and rerun_threshold > 0:
        _set_rerun_baselines(config, targets, results, rerun_threshold)
    live_results = run_benchmark_targets(live_targets, execution_mode, tests_per_instance, repeats) if live_targets else []
    results.update(zip((target["label"] for target in live_targets), live_results))
    return [results[target["label"]] for target in targets]


def _set_rerun_baselines(config, targets, stored_results, rerun_threshold):
    """Give each live run the stored baseline time it's rerun against when it's too far off.

    Only a stored OASISLMF_BASELINE_VERSION baseline counts: it's known before the live runs
    start, so a live run can be checked as soon as it finishes, on the instance it ran on (see
    alpaca.benchmark.executor). A run whose baseline runs live too has nothing to check against
    in time, so it isn't rerun.

    Args:
        config: Validated benchmark configuration dictionary.
        targets: List of targets as returned by build_benchmark_targets. Each live target of
            a group with a successful, timed stored baseline gains 'rerun_against': {'name'
            (the baseline run's name), 'runtime_seconds' (its model runtime) and 'threshold'}.
        stored_results: Results of the stored targets so far, by label.
        rerun_threshold: RERUN_THRESHOLD, see validate_rerun_threshold.
    """
    baseline_version = config.get("OASISLMF_BASELINE_VERSION")
    baselines = {}
    for target in targets:
        result = stored_results.get(target["label"])
        if result is None or result["status"] != "success" or target["run_config"].get("OASISLMF_VERSION") != baseline_version:
            continue
        runtime_seconds = result["step_timings"].get(MODEL_RUNTIME_STEP, result["runtime_seconds"])
        if runtime_seconds:
            baselines[(target["model"], target["test"])] = {
                "name": run_name({**result, "source": STORED_SOURCE, "is_baseline": True}),
                "runtime_seconds": runtime_seconds, "threshold": rerun_threshold,
            }
    for target in targets:
        baseline = baselines.get((target["model"], target["test"]))
        if target["source"] == LIVE_SOURCE and baseline is not None:
            target["rerun_against"] = baseline


def _download_stored_target(config, target):
    """Download a target's stored baseline and describe it like a run that just finished.

    Args:
        config: Validated benchmark configuration dictionary.
        target: The stored target, as returned by build_benchmark_targets.

    Returns:
        dict: A result in run_benchmark_targets' shape, with the version marked as an S3
            baseline and the runtime and memory use read from the stored performance metrics
            (None when the baseline was published without them), the medians of its repeats
            when it was published with REPEATS (see resolve_repeat_timings and
            summarise_repeat_memory). A target with a BASELINE_AS_OF 'snapshot' has
            that copy downloaded, and the result records when it was published as
            'baseline_published_at'. A failed download is reported as a failed
            target rather than raised, so the targets that did run are still reported on.
    """
    result_directory = target["run_config"]["RESULT_DIRECTORY"]
    result = {
        "label": target["label"],
        "model": target["model"],
        "test": target["test"],
        "version": target["version"],
        "status": "success",
        "runtime_seconds": None,
        "total_runtime_seconds": None,
        "step_timings": {},
        "repeat_runtimes": [],
        "memory": None,
    }
    snapshot = target.get("snapshot")
    stamp = {}
    if snapshot is not None:
        result["baseline_published_at"] = snapshot["published_at"]
        stamp = {"stamp": snapshot["stamp"]}
    try:
        download_baseline(
            config["BENCHMARK_BUCKET"], target["model"], target["test"], target["version"], result_directory, config,
            **stamp
        )
    except Exception as error:
        logger.exception(f"Downloading the stored baseline for target '{target['label']}' failed")
        failure = describe_failure(error)
        return {**result, "status": "failed", "failure": {
            "stage": "downloading the stored baseline", "message": failure["message"], "missing_inputs": [],
            "details": None,
        }}

    runtime_seconds, step_timings, repeat_runtimes = resolve_repeat_timings(result_directory, None)
    if runtime_seconds is not None:
        runtime_seconds = round(runtime_seconds)
    return {
        **result,
        "runtime_seconds": runtime_seconds,
        "total_runtime_seconds": runtime_seconds,
        "step_timings": step_timings,
        "repeat_runtimes": repeat_runtimes,
        "memory": summarise_repeat_memory(result_directory),
    }


def _check_repeat_outputs(targets, results, relative_tolerance):
    """Check each repeated live run's repeats all produced the same output as its first run.

    Repeats are the same model, inputs and OasisLMF install on the same instance, so their
    outputs should match exactly (or within COMPARISON_TOLERANCE), file names included. One that doesn't means the
    model's results vary from run to run, which is worth knowing whatever the timings say.
    Stored baselines are left out, as only a baseline's first run's output is stored.

    Args:
        targets: List of targets as returned by build_benchmark_targets.
        results: The matching results, in the same order (see _resolve_targets). A repeated,
            successful live run gains 'repeat_output_differences': the repeats (e.g.
            'repeat 2') whose output didn't match its first run's, or that couldn't be
            compared, empty when they all matched.
    """
    for target, result in zip(targets, results):
        directories = repeat_directories(target["run_config"]["RESULT_DIRECTORY"])
        if target["source"] != LIVE_SOURCE or result["status"] != "success" or len(directories) < 2:
            continue
        repeats = [(f"repeat {number}", directory) for number, directory in enumerate(directories[1:], start=2)]
        try:
            report = build_comparison_reports(("repeat 1", directories[0]), repeats, relative_tolerance)
        except OasisAlpacaError as error:
            logger.warning(f"Could not compare the repeats of {run_name(result)}: {error}")
            result["repeat_output_differences"] = [name for name, _ in repeats]
            continue
        result["repeat_output_differences"] = [
            comparison["target"] for comparison in report["comparisons"]
            if comparison["status"] != "pass" or files_changed(comparison)
        ]
        if result["repeat_output_differences"]:
            logger.warning(f"{run_name(result)}: {', '.join(result['repeat_output_differences'])} output differed from repeat 1")


def _mark_results(config, targets, results):
    """Record on each result where it came from and whether it's the group's baseline.

    Args:
        config: Validated benchmark configuration dictionary.
        targets: List of targets as returned by build_benchmark_targets.
        results: The matching results, in the same order (see _resolve_targets). Each gains
            'source' (LIVE_SOURCE, or STORED_SOURCE when downloaded from BENCHMARK_BUCKET) and
            'is_baseline' (True for an OASISLMF_BASELINE_VERSION target, which every other
            target of its group is then compared against, see _compare_group).
    """
    baseline_version = config.get("OASISLMF_BASELINE_VERSION")
    for target, result in zip(targets, results):
        result["source"] = target["source"]
        result["is_baseline"] = bool(baseline_version) and target["run_config"].get("OASISLMF_VERSION") == baseline_version


def _group_targets(targets, results):
    """Group (target, result) pairs by model and test (see group_name), preserving first-seen order.

    Two different models, or two different tests of one model, are never worth comparing
    against each other - they're expected to produce different output and take different
    amounts of time, so grouping first is what keeps _compare_targets (and the report's
    per-group sections) from treating that as a difference worth flagging.

    Args:
        targets: List of targets as returned by build_benchmark_targets.
        results: The matching results, in the same order (see _resolve_targets).

    Returns:
        list[tuple[str, list[tuple[dict, dict]]]]: (group name, pairs) per distinct model and
            test, in the order each group's first target appears in targets.
    """
    order = []
    groups = {}
    for target, result in zip(targets, results):
        name = group_name(target["model"], target["test"])
        if name not in groups:
            groups[name] = []
            order.append(name)
        groups[name].append((target, result))
    return [(name, groups[name]) for name in order]


def _compare_targets(targets, results, relative_tolerance):
    """Diff each group's targets' output against its reference: the baseline, or else the fastest.

    Args:
        targets: List of targets as returned by build_benchmark_targets.
        results: The matching results, in the same order (see _resolve_targets).
        relative_tolerance: Relative tolerance for numeric CSV cells.

    Returns:
        list[dict]: One {'group', 'report', 'skip_reason', 'manifest_notes'} entry per
            distinct model and test (see _group_targets for the order), from _compare_group.
    """
    return [
        {"group": name, **_compare_group(pairs, relative_tolerance)}
        for name, pairs in _group_targets(targets, results)
    ]


def _compare_group(pairs, relative_tolerance):
    """Diff every successful target's output, within one group, against the group's reference.

    The reference is the group's baseline (an OASISLMF_BASELINE_VERSION target, see
    _mark_results) when it has one, since a baseline/test benchmark asks how the test version
    differs from the baseline, so the rest follow in config order. Without one, every target is
    a peer and the fastest is the reference, with the rest quickest first.

    Args:
        pairs: List of (target, result) for a single group's targets, in build_benchmark_targets
            order (see _group_targets).
        relative_tolerance: Relative tolerance for numeric CSV cells.

    Returns:
        dict: {'report': dict or None, 'skip_reason': str, 'manifest_notes': dict}.
            'report' is the dict from build_comparison_reports, with the compared targets in
            the order described above, to match the report's timing table. 'manifest_notes'
            maps each compared run's name to what keeps it from being like for like with the
            reference (see alpaca.benchmark.manifest.manifest_differences), empty when there's
            no reference, and 'reference' names the reference run whenever there is one. Outputs are worth diffing even when nothing can
            be ranked (every target a stored baseline with no recorded runtime, say), so the
            first target stands in as the reference there. 'report' is None when fewer than
            two of this group's targets succeeded, since there's then nothing to compare
            against, or when a target's output couldn't be read; 'skip_reason' explains why
            in that case, and is '' otherwise. A run's timings are still worth reporting when
            its outputs can't be diffed, so a missing output directory is reported rather
            than raised.
    """
    successful = [(target, result) for target, result in pairs if result["status"] == "success"]
    baseline = next((pair for pair in pairs if pair[1].get("is_baseline")), None)
    if baseline is not None and baseline[1]["status"] != "success" and len(pairs) > 1:
        skip_reason = f"the baseline, {run_name(baseline[1])}, didn't succeed, so there's nothing to compare against"
        logger.warning(f"Skipping result comparison: {skip_reason}")
        return {"report": None, "skip_reason": skip_reason, "manifest_notes": {}}
    if len(successful) < 2:
        if len(pairs) < 2:
            skip_reason = "only one target for this group (add OASISLMF_VERSIONS or OASISLMF_BRANCHES entries)"
        else:
            skip_reason = "fewer than two of this group's targets succeeded"
        logger.warning(f"Skipping result comparison: {skip_reason}")
        return {"report": None, "skip_reason": skip_reason, "manifest_notes": {}}

    if baseline is not None:
        reference = baseline
        compared = [pair for pair in successful if pair[1] is not reference[1]]
    else:
        reference_result = fastest_result([result for _, result in successful])
        if reference_result is None:
            logger.warning("No target reported a runtime, so the first one is compared against instead of the quickest")
            reference_result = successful[0][1]
        reference = next(pair for pair in successful if pair[1] is reference_result)
        by_speed = {result["label"]: index for index, result in enumerate(sort_results_by_speed([r for _, r in successful]))}
        compared = sorted((pair for pair in successful if pair is not reference), key=lambda pair: by_speed[pair[1]["label"]])

    reference_manifest = read_manifest(reference[0]["run_config"]["RESULT_DIRECTORY"])
    manifest_notes = {
        run_name(result): manifest_differences(
            reference_manifest, read_manifest(target["run_config"]["RESULT_DIRECTORY"]),
            run_name(reference[1]), run_name(result),
        )
        for target, result in compared
    }

    try:
        report = build_comparison_reports(
            (run_name(reference[1]), reference[0]["run_config"]["RESULT_DIRECTORY"]),
            [(run_name(result), target["run_config"]["RESULT_DIRECTORY"]) for target, result in compared],
            relative_tolerance,
        )
    except OasisAlpacaError as error:
        logger.warning(f"Skipping result comparison: {error}")
        return {"report": None, "skip_reason": str(error), "manifest_notes": manifest_notes,
                "reference": run_name(reference[1])}
    return {"report": report, "skip_reason": "", "manifest_notes": manifest_notes, "reference": run_name(reference[1])}


def _publish_baselines(config, targets, results, report_path=None, only_version=None):
    """Publish each successful version target's results as that version's stored baseline.

    Branch targets are skipped: a baseline is stored under an OasisLMF version, and a branch
    has none to store it under. A baseline already stored for a version is moved into its
    history rather than overwritten (see alpaca.benchmark.s3_baseline.upload_baseline).
    PUBLISH_TEST_VERSION publishes only the test version's runs (see only_version). It
    publishes them whether or not their output matched the baseline's, since they're what
    that release produces, and the report published beside them records any difference.

    Args:
        config: Validated benchmark configuration dictionary.
        targets: List of targets as returned by build_benchmark_targets.
        results: The matching results, in the same order (see _resolve_targets).
        report_path: The benchmark's saved report, published alongside each baseline.
        only_version: Publish only this version's targets, or None for every version's.
    """
    for target, result in zip(targets, results):
        version = target["run_config"].get("OASISLMF_VERSION")
        if not version or result["status"] != "success" or target["source"] == STORED_SOURCE:
            continue
        if only_version is not None and version != only_version:
            continue
        upload_baseline(
            config["BENCHMARK_BUCKET"], target["model"], target["test"], version,
            target["run_config"]["RESULT_DIRECTORY"], config, report_path
        )


def benchmark_failed(output):
    """Say whether a finished benchmark didn't pass: a run failed or its outputs changed (see benchmark_outcome).

    Args:
        output: dict as returned by main.

    Returns:
        bool: True unless benchmark_outcome is PASSED. A run that isn't like for like with its
            reference is only reported, as its outputs and timings may still be fine, and so is
            a slowdown.
    """
    return benchmark_outcome(output) != PASSED


PASSED, CHANGED, FAILED = "passed", "changed", "failed"
EXIT_STATUSES = {PASSED: 0, FAILED: 1, CHANGED: 3}


def benchmark_outcome(output):
    """Say how a finished benchmark went, telling a run that broke from outputs that changed.

    Args:
        output: dict as returned by main.

    Returns:
        str: FAILED when any run failed or a repeated run's repeats didn't all produce the same
            output; otherwise CHANGED when any group's outputs differ from its reference (every
            run worked, but the numbers aren't the same); otherwise PASSED. The command exits
            with EXIT_STATUSES of it, so a scheduler can flag a change for review differently
            from a failure.
    """
    if any(result["status"] != "success" for result in output["results"]):
        return FAILED
    if any(result.get("repeat_output_differences") for result in output["results"]):
        return FAILED
    if any(group["report"] is not None and group["report"]["status"] != "pass" for group in output["comparison"]):
        return CHANGED
    return PASSED
