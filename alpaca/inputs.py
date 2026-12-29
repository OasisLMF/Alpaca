# Config: (name, description, default)
AMI_ID = ("AMI_ID", "Amazon Machine ID", "ami-09079da11cd2861fa")
AWS_PROFILE = ("AWS_PROFILE", "Named AWS CLI profile to use for AWS calls and the SSM session tunnel (optional)", "")
AWS_REGION = ("AWS_REGION", "region of EC2 instance to create", "eu-west-1")
BASELINE_AS_OF = (
    "BASELINE_AS_OF",
    "Compare against the OASISLMF_BASELINE_VERSION baseline that was current at a date (YYYY-MM-DD, end of that day "
    "UTC) or publish time (YYYYMMDD-HHMMSS, UTC), taken from BENCHMARK_BUCKET's history of that baseline rather than "
    "the latest one (unset uses the latest)",
    ""
)
BENCHMARK_BUCKET = (
    "BENCHMARK_BUCKET",
    "S3 bucket (s3://bucket-name) storing versioned OasisLMF baseline outputs and performance metrics. Any "
    "OASISLMF_VERSIONS entry already stored there is taken from the bucket instead of being run on EC2, and it "
    "is the publish target for PUBLISH_BASELINE",
    ""
)
COMPARISON_TOLERANCE = (
    "COMPARISON_TOLERANCE",
    "Relative tolerance for numeric differences when comparing benchmark run outputs (e.g. 0.005 for 0.5%), "
    "since OasisLMF's Monte Carlo sampling means two runs rarely produce byte-identical loss tables",
    0.005
)
DEBUG = ("DEBUG", "Run using debug mode (must be True to enable)", False)
DISK_GB = ("DISK_GB", "How many GB your EC2 needs to store your data", 100)
DISK_THROUGHPUT = (
    "DISK_THROUGHPUT",
    "Throughput in MiB/s to provision on the instance's gp3 root volume (125 to 750); unset, the volume "
    "gets gp3's free 125, which limits how fast a model downloads from S3",
    125
)
EC2_NAME = (
    "EC2_NAME",
    "Name of EC2 Instance. In a benchmark run this is always overridden per target as "
    "'Alpaca {model} {version}' (e.g. 'Alpaca PiWind 2.5.4'), so concurrent instances are "
    "distinguishable in the AWS console",
    "Alpaca"
)
EXECUTION_MODE = ("EXECUTION_MODE", "How to run a benchmark's comparison models relative to each other: 'parallel' or 'sequential'",
                  "parallel")
IAM_INSTANCE_PROFILE = (
    "IAM_INSTANCE_PROFILE",
    "Instance profile used to allow S3 access and SSM connectivity (must include SSM Agent permissions, "
    "e.g. AmazonSSMManagedInstanceCore)",
    "ProfileName"
)
INSTANCE_TYPE = ("INSTANCE_TYPE", "Server configuration, amount of resources:", "t3.medium")
LOG_LEVEL = ("LOG_LEVEL", "Verbosity of logging", "INFO")
MAX_LIFETIME_HOURS = ("MAX_LIFETIME_HOURS", "Max lifetime of EC2 instance in hours", 2)
OASISLMF_BASELINE_VERSION = (
    "OASISLMF_BASELINE_VERSION",
    "OasisLMF version a benchmark compares OASISLMF_TEST_VERSION against, taken from BENCHMARK_BUCKET when "
    "already stored there (set both together, in place of OASISLMF_VERSIONS), or 'previous' for the OasisLMF "
    "release before OASISLMF_TEST_VERSION",
    ""
)
OASISLMF_BRANCH = ("OASISLMF_BRANCH", "Branch of the OasisLMF repo to install from source, used in place of OASISLMF_VERSION", "")
OASISLMF_BRANCHES = ("OASISLMF_BRANCHES", "JSON array of OasisLMF branches to benchmark, one target each, replaces OASISLMF_BRANCH", [])
OASISLMF_TEST_VERSION = (
    "OASISLMF_TEST_VERSION",
    "OasisLMF version a benchmark always runs live on EC2, even when BENCHMARK_BUCKET already stores it, and "
    "compares against OASISLMF_BASELINE_VERSION (set both together, in place of OASISLMF_VERSIONS), or 'latest' "
    "for the newest OasisLMF release on PyPI",
    ""
)
OASISLMF_VERSION = ("OASISLMF_VERSION", "Specific version of OasisLMF to use", "")
OASISLMF_VERSIONS = (
    "OASISLMF_VERSIONS",
    "JSON array of OasisLMF versions to benchmark, one target each, replaces OASISLMF_VERSION; an entry of 'latest' "
    "is the newest OasisLMF release on PyPI",
    []
)
PATH_TO_DOCKER_COMPOSE = ("PATH_TO_DOCKER_COMPOSE", "Path from base of REPO_LOCATION to docker-compose file (or bash script)",
                          "./docker-compose.yml")
PATH_TO_OASISLMF_JSON = ("PATH_TO_OASISLMF_JSON", "Path from base of REPO_LOCATION to OASISLMF.JSON file", "./oasislmf.json")
PUBLISH_BASELINE = (
    "PUBLISH_BASELINE",
    "When 'True' and BENCHMARK_BUCKET is set, publish each version target's output and performance metrics to "
    "BENCHMARK_BUCKET as that version's new stored baseline, and run every version live rather than reusing a "
    "stored one (branch targets are skipped, having no version to publish under)",
    False
)
PUBLISH_TEST_VERSION = (
    "PUBLISH_TEST_VERSION",
    "When 'True' and BENCHMARK_BUCKET is set, publish the OASISLMF_TEST_VERSION run as that version's new stored "
    "baseline once the benchmark has compared it, while the baseline version is still reused from BENCHMARK_BUCKET "
    "as normal, so the next release can be compared against it without running this one again",
    False
)
PYTEST_ARGS = ("PYTEST_ARGS", "Arguments to pass to PyTest (already uses -vv flag)", "")
REPO_LOCATION = ("REPO_LOCATION", "S3 location (s3://bucket) or link to GitHub repo (https://github.com/name/repo) with data",
                 "https://github.com/OasisLMF/OasisPiWind")
REPO_LOCATIONS = (
    "REPO_LOCATIONS",
    "JSON array of model locations to benchmark, each run at every OASISLMF_VERSIONS/OASISLMF_BRANCHES entry "
    "(benchmark mode)",
    ["https://github.com/OasisLMF/OasisPiWind"]
)
REPEATS = (
    "REPEATS",
    "How many times a benchmark runs each live target on its instance (1 to 10), reporting the median of each "
    "step's time and the range between repeats, so a real change can be told from run-to-run variation",
    1
)
RERUN_THRESHOLD = (
    "RERUN_THRESHOLD",
    "Percentage change in a benchmark run's time against its stored baseline (either way) above which the run is "
    "repeated once on the same instance and the rerun reported in its place, so a one-off slow or fast run "
    "isn't taken as a real change; 0 turns it off, and it doesn't apply with REPEATS above 1",
    10.0
)
RESULT_DIRECTORY = ("RESULT_DIRECTORY", "Where to store results, s3 (s3://bucket) or local (./path/to/local)", "./runs")
S3_MAX_CONCURRENT_REQUESTS = (
    "S3_MAX_CONCURRENT_REQUESTS",
    "How many requests the AWS CLI on the instance makes to S3 at once, for every 'aws s3' transfer there (the "
    "model download from S3 and any results upload to S3); unset, the CLI's own default of 10 applies",
    10
)
SECURITY_GROUP_ID = ("SECURITY_GROUP_ID", "Security group id of EC2 instance", "MySecurityGroup")
SSH_MAX_RETRIES = ("SSH_MAX_RETRIES", "Maximum number of SSH-over-SSM connection attempts before timeout", 60)
SUBNET_ID = ("SUBNET_ID", "Subnet id of EC2 instance", "MySubnetID")
TESTS_PER_INSTANCE = (
    "TESTS_PER_INSTANCE",
    "How a benchmark's TESTS share EC2 instances: 'separate' (the default) runs every test on its own "
    "instance, 'shared' runs all of a model's tests at one OasisLMF version in turn on one instance, "
    "installing OasisLMF and pulling the model only once",
    "separate"
)
TESTS = (
    "TESTS",
    "JSON array of test names to benchmark (benchmark mode), each run from tests/<name>/oasislmf.json in every "
    "REPO_LOCATIONS entry at every OASISLMF_VERSIONS/OASISLMF_BRANCHES entry, replaces PATH_TO_OASISLMF_JSON",
    []
)
