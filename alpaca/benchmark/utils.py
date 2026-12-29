from alpaca.exceptions import OasisAlpacaConfigError
from alpaca.inputs import (
    AMI_ID, SECURITY_GROUP_ID, SUBNET_ID, IAM_INSTANCE_PROFILE, REPO_LOCATIONS, PATH_TO_OASISLMF_JSON, AWS_REGION,
    BASELINE_AS_OF, BENCHMARK_BUCKET, COMPARISON_TOLERANCE, OASISLMF_VERSIONS, OASISLMF_BRANCHES, INSTANCE_TYPE, DISK_GB, LOG_LEVEL,
    EC2_NAME, EXECUTION_MODE, MAX_LIFETIME_HOURS, PUBLISH_BASELINE, PUBLISH_TEST_VERSION, SSH_MAX_RETRIES, AWS_PROFILE, DEBUG,
    REPEATS, RERUN_THRESHOLD, RESULT_DIRECTORY, TESTS, OASISLMF_BASELINE_VERSION, OASISLMF_TEST_VERSION, TESTS_PER_INSTANCE,
    DISK_THROUGHPUT, S3_MAX_CONCURRENT_REQUESTS
)


REQUIRED_CONFIG_BENCHMARK = [
    AMI_ID, SECURITY_GROUP_ID, SUBNET_ID, IAM_INSTANCE_PROFILE, REPO_LOCATIONS
]
OPTIONAL_CONFIG_BENCHMARK = [
    AWS_REGION, BENCHMARK_BUCKET, COMPARISON_TOLERANCE, OASISLMF_VERSIONS, OASISLMF_BRANCHES, INSTANCE_TYPE,
    DISK_GB, LOG_LEVEL, EC2_NAME, EXECUTION_MODE, MAX_LIFETIME_HOURS, PATH_TO_OASISLMF_JSON, PUBLISH_BASELINE,
    SSH_MAX_RETRIES, AWS_PROFILE, DEBUG, RESULT_DIRECTORY, TESTS, OASISLMF_BASELINE_VERSION, OASISLMF_TEST_VERSION,
    TESTS_PER_INSTANCE, BASELINE_AS_OF, PUBLISH_TEST_VERSION, REPEATS, RERUN_THRESHOLD, DISK_THROUGHPUT,
    S3_MAX_CONCURRENT_REQUESTS
]


def validate_tests_config(config):
    """Validate PATH_TO_OASISLMF_JSON/TESTS combinations before any EC2 spend.

    Every target needs exactly one oasislmf.json to run: either the one PATH_TO_OASISLMF_JSON
    names, or tests/<name>/oasislmf.json for each TESTS entry (see
    alpaca.benchmark.scripts.oasislmf_json_path). Setting both would leave it unclear which one
    a target runs, so that's rejected rather than one quietly winning.

    Args:
        config: Validated benchmark configuration dictionary.

    Raises:
        OasisAlpacaConfigError: If neither PATH_TO_OASISLMF_JSON nor TESTS is set, if both
            are, or if a TESTS entry isn't a single directory name.
    """
    tests = config.get("TESTS") or []
    if tests and config.get("PATH_TO_OASISLMF_JSON"):
        raise OasisAlpacaConfigError("Set either PATH_TO_OASISLMF_JSON or TESTS, not both")
    if not tests and not config.get("PATH_TO_OASISLMF_JSON"):
        raise OasisAlpacaConfigError("PATH_TO_OASISLMF_JSON or TESTS is required")
    for test in tests:
        if "/" in test or test in (".", ".."):
            raise OasisAlpacaConfigError(
                f"Every TESTS entry must be a directory name under tests/ (e.g. 'test_1'), got '{test}'"
            )


def validate_version_pair_config(config):
    """Validate OASISLMF_BASELINE_VERSION/OASISLMF_TEST_VERSION combinations before any EC2 spend.

    The pair is an alternative to OASISLMF_VERSIONS that guarantees something is run: the
    baseline version is reused from BENCHMARK_BUCKET when stored there, but the test version
    always runs live (see alpaca.benchmark.s3_baseline.resolve_stored_versions). Half a pair
    has nothing to compare against, and mixing it with OASISLMF_VERSIONS would leave it
    unclear which versions are baselines, so both are rejected rather than guessed at.

    Args:
        config: Validated benchmark configuration dictionary.

    Raises:
        OasisAlpacaConfigError: If only one of the pair is set, if the pair is set alongside
            OASISLMF_VERSIONS, or if both name the same version.
    """
    baseline = config.get("OASISLMF_BASELINE_VERSION")
    test = config.get("OASISLMF_TEST_VERSION")
    if not baseline and not test:
        return
    if not baseline or not test:
        raise OasisAlpacaConfigError("OASISLMF_BASELINE_VERSION and OASISLMF_TEST_VERSION must be set together")
    if config.get("OASISLMF_VERSIONS"):
        raise OasisAlpacaConfigError(
            "Set either OASISLMF_VERSIONS or OASISLMF_BASELINE_VERSION/OASISLMF_TEST_VERSION, not both"
        )
    if baseline == test:
        raise OasisAlpacaConfigError(f"OASISLMF_BASELINE_VERSION and OASISLMF_TEST_VERSION are both '{baseline}'")


MAX_REPEATS = 10


def validate_repeats(config):
    """Validate REPEATS before any EC2 spend.

    Args:
        config: Validated benchmark configuration dictionary. REPEATS is already a whole
            number by now (see alpaca.config.load_config).

    Returns:
        int: How many times each live target runs, 1 (the default) to MAX_REPEATS.

    Raises:
        OasisAlpacaConfigError: If it's below 1 or above MAX_REPEATS, which would keep an
            instance running for many times as long as one run takes.
    """
    repeats = config.get("REPEATS", 1)
    if not 1 <= repeats <= MAX_REPEATS:
        raise OasisAlpacaConfigError(f"REPEATS must be between 1 and {MAX_REPEATS}, got {repeats}")
    return repeats


def validate_rerun_threshold(config):
    """Validate RERUN_THRESHOLD before any EC2 spend.

    Args:
        config: Validated benchmark configuration dictionary. RERUN_THRESHOLD is already a
            number by now (see alpaca.config.load_config).

    Returns:
        float: The percentage change against a stored baseline above which a run is rerun
            once (see alpaca.benchmark.executor), or 0 when reruns are off.

    Raises:
        OasisAlpacaConfigError: If it's negative.
    """
    threshold = config.get("RERUN_THRESHOLD", 10.0)
    if threshold < 0:
        raise OasisAlpacaConfigError(f"RERUN_THRESHOLD must be 0 (off) or a positive percentage, got {threshold}")
    return float(threshold)


VALID_TESTS_PER_INSTANCE = ("separate", "shared")


def validate_tests_per_instance(config):
    """Validate TESTS_PER_INSTANCE before any EC2 spend.

    Args:
        config: Validated benchmark configuration dictionary.

    Returns:
        str: 'separate' (the default) or 'shared'.

    Raises:
        OasisAlpacaConfigError: If it's set to anything else, or to 'shared' without TESTS,
            since there's then only one run per instance to share it with.
    """
    tests_per_instance = config.get("TESTS_PER_INSTANCE") or "separate"
    if tests_per_instance not in VALID_TESTS_PER_INSTANCE:
        raise OasisAlpacaConfigError(
            f"TESTS_PER_INSTANCE must be one of {', '.join(VALID_TESTS_PER_INSTANCE)}, got '{tests_per_instance}'"
        )
    if tests_per_instance == "shared" and not config.get("TESTS"):
        raise OasisAlpacaConfigError("TESTS_PER_INSTANCE 'shared' needs TESTS, as there are no tests to share an instance")
    return tests_per_instance
