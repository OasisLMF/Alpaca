from alpaca.commands import github_folder_link
from alpaca.exceptions import OasisAlpacaConfigError
from urllib.parse import urlparse
import logging
import re

logger = logging.getLogger(__name__)

VALID_EXECUTION_MODES = {"parallel", "sequential"}
LIVE_SOURCE = "live"
STORED_SOURCE = "stored"


def model_name_from_location(location):
    """Derive a short, human-readable model name from a repo location.

    Args:
        location: S3 URI (e.g., 's3://bucket/path') or GitHub URL
            (e.g., 'https://github.com/OasisLMF/OasisPiWind').
            A link to a folder in a GitHub repository also works, see
            alpaca.commands.github_folder_link.

    Returns:
        str: The final path segment of the location. For GitHub repos, a leading
            'Oasis' is stripped (e.g. 'OasisPiWind' -> 'PiWind'), as that prefix is
            on nearly every model repo and adds nothing to a benchmark plan. A folder
            link gives '{repo}-{folder}' with the repository name in full (e.g.
            'models-flood'), so a model from a shared repository never takes the
            name, and so the stored baselines, of a standalone repository's model. The
            ref isn't part of the name, so moving the pin keeps comparing against the
            same baselines.

    Raises:
        OasisAlpacaConfigError: If a folder link can't be used, see
            alpaca.commands.github_folder_link.
    """
    if location.startswith("s3://"):
        return location.rstrip("/").split("/")[-1]
    folder_link = github_folder_link(location)
    if folder_link:
        return f"{folder_link['repo']}-{folder_link['folder'].split('/')[-1]}"
    if "github.com" in location:
        repo_name = re.split(r"[/.]", urlparse(location).path)[2]
        return re.sub(r"^Oasis", "", repo_name) or repo_name
    return location


def benchmark_locations(config):
    """List the model locations a benchmark runs, in configured order without duplicates.

    Args:
        config: Validated benchmark configuration dictionary.

    Returns:
        list[str]: Every REPO_LOCATIONS entry, deduplicated so listing the same model twice
            doesn't run it twice.
    """
    locations = []
    for location in config.get("REPO_LOCATIONS") or []:
        if location and location not in locations:
            locations.append(location)
    return locations


def benchmark_tests(config):
    """List the tests a benchmark runs for each model, in configured order without duplicates.

    Args:
        config: Validated benchmark configuration dictionary.

    Returns:
        list: Every TESTS entry, deduplicated, or [None] when TESTS isn't set, meaning each
            model runs once from PATH_TO_OASISLMF_JSON rather than once per test.
    """
    tests = []
    for test in config.get("TESTS") or []:
        if test and test not in tests:
            tests.append(test)
    return tests or [None]


def oasislmf_json_path(test):
    """Build the path, from the base of a model's REPO_LOCATION, to a test's oasislmf.json.

    Args:
        test: A TESTS entry, e.g. 'test_1'.

    Returns:
        str: 'tests/{test}/oasislmf.json'.
    """
    return f"tests/{test}/oasislmf.json"


def group_name(model, test):
    """Name the group of targets a target is timed and diffed against.

    Targets are only compared within the same model and test, since a different model, or
    the same model run on a different test, is expected to produce different output and
    take a different amount of time.

    Args:
        model: Short model name, see model_name_from_location.
        test: The target's TESTS entry, or None when TESTS isn't set.

    Returns:
        str: '{model} {test}', or just '{model}' when there's no test.
    """
    return f"{model} {test}" if test else model


def benchmark_versions(config):
    """List the OasisLMF versions a benchmark compares, in configured order.

    Args:
        config: Validated benchmark configuration dictionary.

    Returns:
        list: [OASISLMF_BASELINE_VERSION, OASISLMF_TEST_VERSION] when that pair is set (see
            alpaca.benchmark.utils.validate_version_pair_config), otherwise every non-blank
            OASISLMF_VERSIONS entry.
    """
    pair = [config.get("OASISLMF_BASELINE_VERSION"), config.get("OASISLMF_TEST_VERSION")]
    if any(pair):
        return [version for version in pair if version]
    return [version for version in config.get("OASISLMF_VERSIONS") or [] if version]


def oasislmf_sources(config):
    """List the OasisLMF installs a benchmark compares, in configured order.

    Either key on its own is enough, and so is a single entry (which gets a timed run, just
    nothing to compare its output against), but a benchmark with neither has nothing to
    install and is rejected rather than quietly run against whatever PyPI's latest release
    happens to be that day.

    Args:
        config: Validated benchmark configuration dictionary.

    Returns:
        list[tuple]: One (branch, version) pair per install, where exactly one of the two is
            set: version entries first (see benchmark_versions), then OASISLMF_BRANCHES
            entries, without duplicates.

    Raises:
        OasisAlpacaConfigError: If there's no version (see benchmark_versions) and no
            OASISLMF_BRANCHES entry.
    """
    sources = [(None, version) for version in benchmark_versions(config)]
    sources.extend((branch, None) for branch in config.get("OASISLMF_BRANCHES") or [] if branch)

    deduplicated = []
    for source in sources:
        if source not in deduplicated:
            deduplicated.append(source)
    if not deduplicated:
        raise OasisAlpacaConfigError(
            "Nothing to benchmark: set OASISLMF_VERSIONS, OASISLMF_BASELINE_VERSION and OASISLMF_TEST_VERSION, "
            "or OASISLMF_BRANCHES"
        )
    return deduplicated


def source_label(branch, version):
    """Build a human-readable install-source label for one benchmark target.

    Args:
        branch: OASISLMF_BRANCHES entry for this target, or None when it's a version target.
        version: OASISLMF_VERSIONS entry for this target, or None when it's a branch target.

    Returns:
        str: 'OasisLMF branch:{branch}' for a branch target, otherwise 'OasisLMF {version}'.
    """
    return f"OasisLMF branch:{branch}" if branch else f"OasisLMF {version}"


def resolve_execution_mode(config):
    """Read and validate EXECUTION_MODE from a benchmark config.

    Args:
        config: Validated benchmark configuration dictionary.

    Returns:
        str: 'parallel' (the default) or 'sequential'.

    Raises:
        OasisAlpacaConfigError: If EXECUTION_MODE is set to anything else.
    """
    execution_mode = config.get("EXECUTION_MODE", "parallel")
    if execution_mode not in VALID_EXECUTION_MODES:
        raise OasisAlpacaConfigError(
            f"EXECUTION_MODE must be one of {sorted(VALID_EXECUTION_MODES)}, got '{execution_mode}'"
        )
    return execution_mode


def build_benchmark_plan(config, targets, tests_per_instance="separate", repeats=1):
    """Build a benchmark plan for display from a validated config and its targets.

    Args:
        config: Validated benchmark configuration dictionary.
        targets: List of targets as returned by build_benchmark_targets.
        tests_per_instance: 'separate' or 'shared' (see TESTS_PER_INSTANCE), which decides how
            many EC2 instances the targets that run live need.
        repeats: How many times each live target runs on its instance (see REPEATS).

    Returns:
        dict: With keys 'instances' (how many EC2 instances the live targets will launch),
            'models' (each distinct model name under benchmark, see
            model_name_from_location), 'targets' (one '{model}: {install source}' line per
            target, or '{model} {test}: {install source}' when TESTS is set, marking the
            OASISLMF_BASELINE_VERSION target '(baseline)' and any target taken from
            BENCHMARK_BUCKET rather than run '(from S3)', adding when it was published for a
            BASELINE_AS_OF pick, e.g. '(baseline, from S3, published 2026-10-08 14:12 UTC)') and
            'execution_mode'.

    Raises:
        OasisAlpacaConfigError: If EXECUTION_MODE is set to something other than
            'parallel' or 'sequential'.
    """
    models = []
    for target in targets:
        if target["model"] not in models:
            models.append(target["model"])

    target_lines = []
    baseline_version = config.get("OASISLMF_BASELINE_VERSION")
    for target in targets:
        tags = []
        if baseline_version and target["run_config"].get("OASISLMF_VERSION") == baseline_version:
            tags.append("baseline")
        if target["source"] == STORED_SOURCE:
            tags.append("from S3")
        if target.get("snapshot") is not None:
            tags.append(f"published {target['snapshot']['published_at']:%Y-%m-%d %H:%M} UTC")
        suffix = f" ({', '.join(tags)})" if tags else ""
        target_lines.append(f"{group_name(target['model'], target['test'])}: {target['source_label']}{suffix}")

    live = [target for target in targets if target["source"] != STORED_SOURCE]
    instance_keys = {
        (target["run_config"]["REPO_LOCATION"], target["version"]) if tests_per_instance == "shared" else target["label"]
        for target in live
    }
    return {
        "models": models, "targets": target_lines, "execution_mode": resolve_execution_mode(config),
        "instances": len(instance_keys), "tests_per_instance": tests_per_instance, "repeats": repeats,
    }


SHARED_MODEL_CONFIG_KEYS = [
    "AMI_ID", "SECURITY_GROUP_ID", "SUBNET_ID", "IAM_INSTANCE_PROFILE", "PATH_TO_OASISLMF_JSON",
    "AWS_REGION", "INSTANCE_TYPE", "DISK_GB", "DISK_THROUGHPUT", "S3_MAX_CONCURRENT_REQUESTS", "LOG_LEVEL",
    "MAX_LIFETIME_HOURS", "SSH_MAX_RETRIES", "AWS_PROFILE", "DEBUG"
]


def _target_slug(name, version_label, taken):
    """Build a unique, path-safe directory name for one benchmark target.

    Args:
        name: The target's group name, see group_name.
        version_label: The target's version label, e.g. '2.5.6' or 'branch:my-branch'.
        taken: Slugs already used by earlier targets, to disambiguate against.

    Returns:
        str: '{name}-{version_label}' with anything outside [A-Za-z0-9._-] replaced by '-',
            suffixed with a counter if an earlier target already claimed that name (two
            locations can share a model name).
    """
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{name}-{version_label}").strip("-")
    if slug not in taken:
        return slug
    suffix = 2
    while f"{slug}-{suffix}" in taken:
        suffix += 1
    return f"{slug}-{suffix}"


def build_benchmark_targets(config, stored_versions=()):
    """Build one benchmark target per model location, test and OasisLMF install under comparison.

    Targets are peers: every location in REPO_LOCATIONS is paired with every TESTS entry (or
    run once from PATH_TO_OASISLMF_JSON when TESTS isn't set) and every OasisLMF install in
    OASISLMF_VERSIONS/OASISLMF_BRANCHES, and all of them are run, timed and diffed against
    the other targets of the same model and test (see alpaca.benchmark.main). A test target
    runs tests/<name>/oasislmf.json (see oasislmf_json_path) as its PATH_TO_OASISLMF_JSON, so
    it's an ordinary model run on its own EC2 instance like any other target. Each target
    reuses every shared EC2 setting from the benchmark config but gets its own REPO_LOCATION,
    PATH_TO_OASISLMF_JSON, OASISLMF_VERSION/OASISLMF_BRANCH, EC2_NAME and RESULT_DIRECTORY,
    since the runs execute
    as ordinary, independent 'alpaca model' runs (which may happen concurrently) and must
    not race on the same instance settings or output directory. A branch always takes
    priority over a version on its own target (see alpaca.commands.oasislmf_install_commands),
    so a branch target carries no version at all. EC2_NAME is always derived as
    'Alpaca {model} {version}' (e.g. 'Alpaca PiWind 2.5.4', 'Alpaca PiWind
    branch:my-branch', or 'Alpaca PiWind test_1 2.5.4' for a test target), overriding any EC2_NAME set at the top level, so concurrent
    instances are identifiable in the AWS console rather than all sharing one name.

    Args:
        config: Validated benchmark configuration dictionary.
        stored_versions: (model, test, version) triples already held in BENCHMARK_BUCKET
            (see alpaca.benchmark.s3_baseline.resolve_stored_versions), with test None when
            TESTS isn't set. A version target whose triple is listed here is marked as
            stored, and is downloaded instead of run on EC2.

    Returns:
        list[dict]: One entry per target, location by location then test by test, each
            with keys 'label' (a unique, path-safe name for the target), 'model' (short model
            name, see model_name_from_location), 'test' (the TESTS entry, or None when TESTS
            isn't set), 'version' (the pinned version, or 'branch:{name}' when
            a branch is set), 'source_label' (see source_label),
            'source' (LIVE_SOURCE, or STORED_SOURCE when it comes from BENCHMARK_BUCKET) and
            'run_config' (a config dict suitable for alpaca.model.main.main).

    Raises:
        OasisAlpacaConfigError: If REPO_LOCATIONS holds no model to benchmark, or there's no
            version or branch to install (see oasislmf_sources).
    """
    locations = benchmark_locations(config)
    if not locations:
        raise OasisAlpacaConfigError("REPO_LOCATIONS must hold at least one model location to benchmark")

    result_directory = config.get("RESULT_DIRECTORY", "./runs").rstrip("/")
    if result_directory.startswith("s3://"):
        raise OasisAlpacaConfigError(
            f"RESULT_DIRECTORY must be a local path for a benchmark, as the timings and output comparison are read "
            f"from the downloaded results, got '{result_directory}'"
        )
    sources = oasislmf_sources(config)
    tests = benchmark_tests(config)
    if resolve_execution_mode(config) == "parallel":
        config["DEBUG"] = False

    targets = []
    labels = set()
    for location in locations:
        model = model_name_from_location(location)
        for test in tests:
            name = group_name(model, test)
            for branch, version in sources:
                version_label = f"branch:{branch}" if branch else version
                label = _target_slug(name, version_label, labels)
                labels.add(label)

                run_config = {key: config[key] for key in SHARED_MODEL_CONFIG_KEYS if key in config}
                run_config["EC2_NAME"] = f"Alpaca {name} {version_label}"
                run_config["REPO_LOCATION"] = location
                run_config["RESULT_DIRECTORY"] = f"{result_directory}/{label}"
                if test:
                    run_config["PATH_TO_OASISLMF_JSON"] = oasislmf_json_path(test)
                if branch:
                    run_config["OASISLMF_BRANCH"] = branch
                else:
                    run_config["OASISLMF_VERSION"] = version

                stored = version and (model, test, version) in stored_versions
                targets.append({
                    "label": label,
                    "model": model,
                    "test": test,
                    "version": version_label,
                    "source_label": source_label(branch, version),
                    "source": STORED_SOURCE if stored else LIVE_SOURCE,
                    "run_config": run_config,
                })
    return targets


def format_benchmark_plan(plan):
    """Format a benchmark plan for display.

    Args:
        plan: dict as returned by build_benchmark_plan, with 'models', 'targets' and
            'execution_mode' keys.

    Returns:
        str: Human-readable multi-line benchmark plan.
    """
    lines = ["Benchmark configuration loaded", "", "Models:"]
    lines.extend(f"- {model}" for model in plan["models"])
    lines.append("")
    lines.append("Targets:")
    lines.extend(f"- {target}" for target in plan["targets"])
    lines.append("")
    lines.append("Execution mode:")
    lines.append(plan["execution_mode"])
    if "instances" in plan:
        lines.append("")
        lines.append("EC2 instances:")
        sharing = " (tests share an instance per version)" if plan.get("tests_per_instance") == "shared" else ""
        lines.append(f"{plan['instances']}{sharing}")
    if plan.get("repeats", 1) > 1:
        lines.append("")
        lines.append("Repeats:")
        lines.append(f"{plan['repeats']} runs of each live target on its instance, reported as medians")
    return "\n".join(lines)
