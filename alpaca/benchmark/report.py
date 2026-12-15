from alpaca.benchmark.timing import (
    MODEL_RUNTIME_STEP, build_timing_table, fastest_result, format_timing_table, green, sort_results_by_speed
)
from alpaca.benchmark.comparison import format_comparison_reports
from alpaca.benchmark.memory import format_memory, format_size, memory_warnings
from alpaca.benchmark.scripts import STORED_SOURCE, group_name
from pathlib import Path

REPORT_FILENAME = "benchmark_report.txt"


def run_name(result):
    """Name a run as it appears throughout the report.

    Args:
        result: One entry as returned by run_benchmark_targets.

    Returns:
        str: '{model} {version}', e.g. 'PiWind 2.5.6', or '{model} {test} {version}' (e.g.
            'PiWind test_1 2.5.6') when the run is one of a TESTS benchmark's, followed by
            '(baseline)' for the run the others are compared against (see
            alpaca.benchmark.main._mark_results) and '(from S3)' for one downloaded from
            BENCHMARK_BUCKET rather than run, e.g. 'PiWind 2.5.6 (baseline, from S3)', with the
            date it was published when BASELINE_AS_OF picked it, e.g. 'PiWind 2.5.6 (baseline,
            from S3, 2026-10-08)'.
    """
    tags = []
    if result.get("is_baseline"):
        tags.append("baseline")
    if result.get("source") == STORED_SOURCE:
        tags.append("from S3")
    if result.get("baseline_published_at") is not None:
        tags.append(f"{result['baseline_published_at']:%Y-%m-%d}")
    suffix = f" ({', '.join(tags)})" if tags else ""
    return f"{group_name(result['model'], result['test'])} {result['version']}{suffix}"


def format_runtime(runtime_seconds):
    """Format a run's runtime for the report's run summary.

    Args:
        runtime_seconds: Runtime in seconds, or None when a stored baseline has no
            recorded performance metrics to read a runtime from.

    Returns:
        str: e.g. '210s', or 'runtime unknown' when there's no runtime to show.
    """
    return "runtime unknown" if runtime_seconds is None else f"{runtime_seconds}s"


def _baseline(group_results):
    """Find the group's baseline run, the one every other run is compared against, if it has one."""
    return next((result for result in group_results if result.get("is_baseline")), None)


def _ordered(group_results):
    """Order a group's runs for the report: the baseline then config order, or quickest first."""
    baseline = _baseline(group_results)
    if baseline is None:
        return sort_results_by_speed(group_results)
    return [baseline, *(result for result in group_results if result is not baseline)]


def _runtime_change(result, baseline):
    """Describe a run's runtime change from the baseline, e.g. '-38.8% vs baseline', or '' when unknown.

    When either run was repeated (see REPEATS), a change whose two runs' ranges of repeat
    runtimes overlap is marked as within run-to-run variation, since the repeats show a
    difference that size can happen without anything having changed.
    """
    if baseline is None or result is baseline or baseline["status"] != "success" or result["status"] != "success":
        return ""
    baseline_seconds, result_seconds = _precise_runtime(baseline), _precise_runtime(result)
    if not baseline_seconds or result_seconds is None:
        return ""
    change = (result_seconds - baseline_seconds) / baseline_seconds * 100
    note = ", within run-to-run variation" if _ranges_overlap(baseline, result) else ""
    return f", {change:+.1f}% vs baseline{note}"


def _ranges_overlap(baseline, result):
    """Say whether two runs' repeat runtimes overlap, when at least one of them was repeated."""
    baseline_runtimes, result_runtimes = baseline.get("repeat_runtimes") or [], result.get("repeat_runtimes") or []
    if not baseline_runtimes or not result_runtimes or max(len(baseline_runtimes), len(result_runtimes)) < 2:
        return False
    return min(result_runtimes) <= max(baseline_runtimes) and min(baseline_runtimes) <= max(result_runtimes)


def _format_repeats(result):
    """Describe a repeated run's spread for its summary line, e.g. ' median of 3, range 455-471s', or ''."""
    runtimes = result.get("repeat_runtimes") or []
    if result["status"] != "success" or len(runtimes) < 2:
        return ""
    return f" median of {len(runtimes)}, range {round(min(runtimes))}-{round(max(runtimes))}s"


def _format_repeat_outputs(group_results):
    """Report, for each repeated live run of a group, whether every repeat's output matched its first run's."""
    checked = [result for result in group_results if "repeat_output_differences" in result]
    if not checked:
        return []
    lines = ["Repeat outputs (each repeat against its own first run):"]
    for result in checked:
        differences = result["repeat_output_differences"]
        if differences:
            lines.append(f"- {run_name(result)}: {', '.join(differences)} differed from repeat 1")
        else:
            lines.append(f"- {run_name(result)}: all {len(result['repeat_runtimes'])} repeats matched")
    return lines


def _memory_change(result, baseline):
    """Describe a run's peak memory change from the baseline, e.g. '+2.1% vs baseline', or '' when unknown."""
    if baseline is None or result is baseline or baseline["status"] != "success" or result["status"] != "success":
        return ""
    if not baseline.get("memory") or not result.get("memory"):
        return ""
    baseline_peak, result_peak = baseline["memory"]["peak_used_kib"], result["memory"]["peak_used_kib"]
    change = (result_peak - baseline_peak) / baseline_peak * 100
    return f", {change:+.1f}% vs baseline"


def _format_repeat_memory(result):
    """Describe a repeated run's peak memory spread, e.g. ', median of 3, range 9.6 GiB-10.1 GiB', or ''."""
    peaks = (result.get("memory") or {}).get("repeat_peaks_kib") or []
    if result["status"] != "success" or len(peaks) < 2:
        return ""
    return f", median of {len(peaks)}, range {format_size(min(peaks))}-{format_size(max(peaks))}"


def _memory_summary(result, baseline, any_memory):
    """Describe a run's memory use for its run summary line, or '' when no run in the report recorded any.

    A run without memory figures is only called out when another run has them, i.e. a stored
    baseline published before memory was sampled, so a report on runs that predate it reads as
    it always did. A repeated run shows its median peak and the range across its repeats.
    """
    if result.get("memory"):
        return f"; {format_memory(result['memory'])}{_format_repeat_memory(result)}{_memory_change(result, baseline)}"
    if any_memory and result["status"] == "success":
        return "; memory not recorded"
    return ""


def _format_reruns(results):
    """List the runs that were rerun for being too far from their stored baseline's time, or [] if none were.

    Each line gives the first run's time and change, and whether the rerun is what's reported
    (see alpaca.benchmark.executor._rerun_if_far_off), followed by a blank line.
    """
    reruns = [result for result in results if result.get("rerun")]
    if not reruns:
        return []
    threshold = reruns[0]["rerun"]["threshold"]
    lines = [f"Reruns (more than {threshold:g}% either way from the stored baseline's time, so run once more on the same "
             f"instance):"]
    for result in reruns:
        rerun = result["rerun"]
        first = f"first run {format_runtime(round(rerun['first_seconds']))} ({rerun['first_change']:+.1f}% vs baseline)"
        if rerun["rerun_failed"]:
            lines.append(f"- {run_name(result)}: {first}; the rerun failed, so the first run is reported")
        else:
            lines.append(f"- {run_name(result)}: {first}; the rerun is reported above, the first run is kept in "
                         f"{rerun['first_run_directory']}")
    lines.append("")
    return lines


def _precise_runtime(result):
    """A run's model runtime before rounding, so its change matches the timing table's."""
    return result["step_timings"].get(MODEL_RUNTIME_STEP, result["runtime_seconds"])


def _format_manifest_notes(reference_name, manifest_notes):
    """Format the like-for-like check of every compared run against the reference."""
    lines = [f"Like-for-like check against {reference_name}:"]
    for name, notes in manifest_notes.items():
        if notes:
            lines.append(f"- {name}: not like for like")
            lines.extend(f"    - {note}" for note in notes)
        else:
            lines.append(f"- {name}: same instance type, AMI and inputs")
    return "\n".join(lines)


def _group_results(results):
    """Group results by model and test (see group_name), preserving first-seen order.

    Args:
        results: list[dict] as returned by run_benchmark_targets.

    Returns:
        list[tuple[str, list[dict]]]: (group name, group_results) per distinct model and
            test, in the order each group's first result appears in results.
    """
    order = []
    groups = {}
    for result in results:
        name = group_name(result["model"], result["test"])
        if name not in groups:
            groups[name] = []
            order.append(name)
        groups[name].append(result)
    return [(name, groups[name]) for name in order]


def build_report_text(results, comparison_groups, colour=False):
    """Build a single, human-readable report combining every target's timings and,
    where available, their output comparison.

    Without a baseline, every run is a peer within its own group (model and test, see
    group_name), so each group's section is ordered by speed rather than by config: the run
    summary lists each group's targets quickest first, and a group's timing table columns run
    left to right from quickest to slowest, with any run that couldn't be ranked (failed, or a
    stored baseline with no recorded runtime) last. With one (OASISLMF_BASELINE_VERSION), the
    baseline comes first and the rest follow in config order, each run summary line and timing
    cell showing its signed change from the baseline, so a negative change is faster. Either
    way, each group ends with a like-for-like check of every compared run's instance and inputs
    against the reference (see alpaca.benchmark.manifest). Comparison - both timing and output - is scoped
    per group (see alpaca.benchmark.main._compare_targets): a group's targets are only ever
    compared against other targets of that *same* model and test (different
    OASISLMF_VERSIONS/BRANCHES of it), never against a different model's or test's targets,
    since those are expected to produce different output and take a different amount of
    time - that's not a regression, just a different thing. A benchmark spanning only one
    group (still the most common case) reads as a single flat report, with no redundant
    group heading.

    Args:
        results: list[dict] as returned by run_benchmark_targets, one entry per target,
            each with 'model', 'version', 'status', 'runtime_seconds' and 'step_timings'.
            Targets taken from a stored S3 baseline appear here too, so they're timed and
            compared exactly like a run that just executed.
        comparison_groups: list[dict] from alpaca.benchmark.main._compare_targets, one
            {'group', 'report', 'skip_reason'} entry per distinct model and test. 'report' is
            a dict from build_comparison_reports, or None if comparison was skipped for that
            group (see 'skip_reason' then).
        colour: Whether to highlight the quickest run of each group, and the quickest run of
            each step, in green. Left off for the saved report, which is read as plain text.

    Returns:
        str: The full report text: a run summary line per target (quickest first within its
            group) with its runtime and, where it was sampled, its peak memory use (see
            alpaca.benchmark.memory), then any runs that swapped or had a process killed for
            running out of memory, then any failed runs, then one section per group with its
            own step-by-step timing table and output comparison (or a note explaining why
            either was skipped).
    """
    result_groups = _group_results(results)
    multi_group = len(result_groups) > 1
    comparison_by_group = {group["group"]: group for group in comparison_groups}

    any_memory = any(result.get("memory") for result in results)
    lines = ["Benchmark Report", "=" * len("Benchmark Report"), "", "Runs:"]
    for _, group_results in result_groups:
        fastest = fastest_result(group_results)
        baseline = _baseline(group_results)
        for result in _ordered(group_results):
            runtime = f"{format_runtime(result['runtime_seconds'])}{_format_repeats(result)}{_runtime_change(result, baseline)}"
            memory = _memory_summary(result, baseline, any_memory)
            line = f"- {run_name(result)}: {result['status']} ({runtime}{memory})"
            lines.append(green(line) if colour and result is fastest else line)
    lines.append("")

    lines.extend(_format_reruns(results))

    warned = [(result, memory_warnings(result.get("memory"))) for result in results]
    warned = [(result, warnings) for result, warnings in warned if warnings]
    if warned:
        lines.append("Memory warnings:")
        for result, warnings in warned:
            lines.extend(f"- {run_name(result)}: {warning}" for warning in warnings)
        lines.append("")

    failed = [result for result in results if result["status"] != "success" and result.get("failure")]
    if failed:
        lines.append("Failed runs:")
        for result in failed:
            failure = result["failure"]
            lines.append(f"- {run_name(result)}: failed during {failure['stage']}")
            lines.append(f"    {failure['message']}")
            lines.extend(f"    missing input file: {path}" for path in failure.get("missing_inputs") or [])
            if failure.get("details"):
                lines.append(f"    details: {failure['details']}")
        lines.append("")

    sections = []
    for name, group_results in result_groups:
        section = []
        if multi_group:
            section.append(name)
            section.append("-" * len(name))

        successful = [result for result in group_results if result["status"] == "success"]
        fastest = fastest_result(group_results)
        baseline = _baseline(group_results)
        if baseline is not None and baseline["status"] != "success":
            baseline = None
        if fastest is not None and len(successful) > 1:
            ordered_successful = [result for result in _ordered(group_results) if result["status"] == "success"]
            repeated = " Times are medians of each run's repeats." if any(
                len(result.get("repeat_runtimes") or []) > 1 for result in ordered_successful
            ) else ""
            if baseline is not None:
                section.append(f"Step timings (change against the baseline, negative is faster):{repeated}")
            else:
                section.append(f"Step timings (quickest run first, left to right):{repeated}")
            rows = build_timing_table([(run_name(result), result["step_timings"]) for result in ordered_successful])
            names = [run_name(result) for result in ordered_successful]
            reference_index = 0 if baseline is not None else None
            section.append(format_timing_table(names, rows, colour, reference_index) if rows else "No timing data available.")
            section.append("")

        comparison = comparison_by_group.get(name)
        if comparison is not None and comparison["report"] is not None:
            section.append(format_comparison_reports(comparison["report"]))
        else:
            skip_reason = comparison["skip_reason"] if comparison is not None else "no comparison data for this group"
            section.append(f"Output comparison skipped: {skip_reason}.")

        repeat_outputs = _format_repeat_outputs(group_results)
        if repeat_outputs:
            section.append("")
            section.extend(repeat_outputs)

        if comparison is not None and comparison.get("manifest_notes"):
            section.append("")
            section.append(_format_manifest_notes(comparison["reference"], comparison["manifest_notes"]))

        sections.append(section)

    for index, section in enumerate(sections):
        lines.extend(section)
        if index < len(sections) - 1:
            lines.append("")

    return "\n".join(lines)


def write_report(report_text, result_directory):
    """Write the benchmark report to a file alongside the targets' result directories.

    Args:
        report_text: Text built by build_report_text.
        result_directory: The shared parent directory every target's RESULT_DIRECTORY
            subfolder lives under.

    Returns:
        Path: Where the report was written.
    """
    report_path = Path(result_directory) / REPORT_FILENAME
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_text)
    return report_path
