# Alpaca

Alpaca is a command line tool for running Oasis models on throwaway EC2 instances. It
creates an instance, installs Python and OasisLMF on it, pulls down your model, runs it,
brings the results back and terminates the instance again, so nothing is left behind to pay
for.

There are four run types:

| Command | What it does |
| --- | --- |
| `alpaca model <config.json>` | Runs `oasislmf model run` against your model |
| `alpaca pytest <config.json>` | Runs your model repository's pytest suite |
| `alpaca api <config.json>` | Deploys the Oasis platform on the instance and does an API run |
| `alpaca benchmark <config.json>` | Runs the same model across several OasisLMF versions/branches and compares their timings and outputs |

Every command takes one argument: the path to an Alpaca config file. Running

```
alpaca
```

with no arguments (or with `help`, `-h` or `--help`) lists all available subcommands, and
any subcommand with `-h` (or no config) prints its usage. `alpaca version` reports the
installed version.

## Installation

```
pip install -r requirements.txt
pip install -e .
```

This puts the `alpaca` entry point on your `PATH`. For development, also install the test
dependencies:

```
pip install -r requirements-dev.txt
```

`setup.py` declares Python 3.8 or newer; CI runs the suite on Python 3.12.

## AWS login

Alpaca uses boto3 to connect to AWS. To allow your AWS account to be accessed to create
the instance, boto3 will require either you to have the environment variables
`AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` both set, or to have credentials in a .aws
folder, which can be obtained with the command `aws configure` using the aws cli.

If your AWS CLI uses a named profile, set the optional `AWS_PROFILE` config value; it is
applied to both the boto3 calls and the SSM tunnel.

## Connecting to instances

Alpaca connects to instances entirely over AWS Systems Manager (SSM) rather than a static
`.pem` key, so there's no `KEY_NAME` / `KEY_PATH` config or key file to manage. Each run
generates a throwaway SSH keypair in memory, authorises it on the instance for 60 seconds via
EC2 Instance Connect, and tunnels the SSH session through
`aws ssm start-session --document-name AWS-StartSSHSession`.

A few things need to be in place for that to work:

* **On your machine**: both the AWS CLI v2 and the
  [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
  must be installed and on your `PATH`. Alpaca shells out to `aws ssm start-session`, so if
  either is missing you will see connection attempts time out rather than a clear error.
* **Your AWS user or role** needs `ssm:StartSession` (on the instance and on the
  `AWS-StartSSHSession` document), `ssm:DescribeInstanceInformation` and
  `ec2-instance-connect:SendSSHPublicKey` in addition to the usual EC2 permissions
  (`ec2:RunInstances`, `ec2:CreateTags`, `ec2:DescribeInstances`,
  `ec2:TerminateInstances`, and `iam:PassRole` for `IAM_INSTANCE_PROFILE`). This is new:
  with `.pem` keys, connecting needed no SSM or Instance Connect permissions at all.
* **`IAM_INSTANCE_PROFILE`** is now a required config value, and the role behind it must let the
  SSM Agent register. The `AmazonSSMManagedInstanceCore` managed policy is enough, alongside
  whatever S3 access your run needs.
* **`AMI_ID`** must point at an image with both the SSM Agent and the `ec2-instance-connect`
  package preinstalled. Canonical's Ubuntu 20.04+ and Amazon Linux 2 images have both; a
  stripped-down custom image may not, and the failure looks like Alpaca waiting out its retries.
* **`SECURITY_GROUP_ID`** no longer needs an inbound port 22 rule, as nothing connects to the
  instance directly. Only outbound access is required (for pip, GitHub and S3).

A benchmark that uses `BENCHMARK_BUCKET` also reads and writes S3 from your own machine
rather than from the instance, so your local credentials need `s3:ListBucket`,
`s3:GetObject` and (for `PUBLISH_BASELINE`) `s3:PutObject` and `s3:DeleteObject` on that
bucket. Deleting is only used to move a replaced baseline into its history.

Alpaca waits for the SSM Agent to register and then retries the SSH connection, both up to
`SSH_MAX_RETRIES` attempts three seconds apart (60 attempts, so three minutes, by default).

## Config

To use Alpaca, first create an alpaca config. This can be easily done by the command

```
alpaca create-config
```

which will list all subcommands available (config varies by type). `alpaca create-config
model`, `... pytest`, `... api` and `... benchmark` skip the prompt and go straight to that
type. Examples of Alpaca config can be found in the `example_configs` folder, and the config
creation tool will assist you in creating your own by providing help text and defaults
for all given options. The result is saved wherever you ask, defaulting to
`./myalpacaconfig.json`.

To override config that is missing from your config file, you can set the environment
variable `ALPACA_{config}`, which will replace the config if it is missing from your config
file. Please note that `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` are boto3 environment
variables and not Alpaca ones and will not have the `ALPACA_` prefix.

The benchmark keys that hold several values (`REPO_LOCATIONS`, `OASISLMF_VERSIONS`,
`OASISLMF_BRANCHES`, `TESTS`) take a JSON array in the config file. Since an environment variable and
an interactive answer can only hold text, they also accept a JSON array as a string
(`'["2.5.6", "2.5.4"]'`) or a single bare value, which is read as a one-entry list.

Every value can be given either in its natural JSON type or as text holding it, since text
is all an environment variable or a typed answer can carry. Alpaca types each key as it
loads the config:

* **Numbers** (`DISK_GB`, `DISK_THROUGHPUT`, `S3_MAX_CONCURRENT_REQUESTS`,
  `MAX_LIFETIME_HOURS`, `SSH_MAX_RETRIES`, `COMPARISON_TOLERANCE`)
  accept `100` or `"100"`, and a value that isn't a number is rejected as the config loads,
  before anything is created in AWS.
* **Switches** (`DEBUG`, `PUBLISH_BASELINE`) are on for `true` or `"True"` in any case, and
  off for anything else, so `"no"` reads as off rather than as an error.

### Required config

| Key | model | pytest | api | benchmark |
| --- | --- | --- | --- | --- |
| `AMI_ID` — Amazon Machine Image to launch | ✔ | ✔ | ✔ | ✔ |
| `SECURITY_GROUP_ID` — security group for the instance | ✔ | ✔ | ✔ | ✔ |
| `SUBNET_ID` — subnet for the instance | ✔ | ✔ | ✔ | ✔ |
| `IAM_INSTANCE_PROFILE` — instance profile granting SSM and S3 access | ✔ | ✔ | ✔ | ✔ |
| `REPO_LOCATION` — GitHub URL or `s3://bucket` holding the model | ✔ | ✔ | ✔ | |
| `REPO_LOCATIONS` — JSON array of model locations to benchmark | | | | ✔ |
| `PATH_TO_OASISLMF_JSON` — path to `oasislmf.json` within the repo | ✔ | | ✔ | ✔\* |
| `PATH_TO_DOCKER_COMPOSE` — path to the compose file or deploy script | | | ✔ | |

\* a benchmark takes either `PATH_TO_OASISLMF_JSON` or `TESTS`, not both

### Optional config

| Key | Default | Applies to | Description |
| --- | --- | --- | --- |
| `AWS_REGION` | `eu-west-1` | all | Region to create the instance in |
| `AWS_PROFILE` | *(none)* | all | Named AWS CLI profile for both boto3 and the SSM tunnel |
| `INSTANCE_TYPE` | `t3.medium` | all | EC2 instance type |
| `DISK_GB` | `100` | all | Root EBS volume size in GB |
| `DISK_THROUGHPUT` | *(gp3's 125)* | all | Root volume throughput in MiB/s (125–750) — see [Faster downloads from S3](#faster-downloads-from-s3) |
| `S3_MAX_CONCURRENT_REQUESTS` | *(the CLI's 10)* | all | Requests the instance's AWS CLI makes to S3 at once, for the model download and any results upload |
| `EC2_NAME` | `Alpaca` | all | `Name` tag of the instance (overridden per target in a benchmark) |
| `MAX_LIFETIME_HOURS` | `2` | all | Written to the instance's `ALPACA_END_TIME` tag |
| `SSH_MAX_RETRIES` | `60` | all | SSM registration and SSH-over-SSM attempts, three seconds apart |
| `LOG_LEVEL` | `INFO` | all | Log level for Alpaca, botocore, paramiko and urllib3 (upper case) |
| `DEBUG` | `False` | all | `True` steps through the run one command at a time (benchmarks: `sequential` only) |
| `RESULT_DIRECTORY` | `./runs` | all | Where results go: a local path, or `s3://bucket` to have the instance upload them (a benchmark needs a local path) |
| `OASISLMF_VERSION` | *(latest)* | model, pytest, api | Released OasisLMF version to pip install |
| `OASISLMF_BRANCH` | *(none)* | model, pytest, api | OasisLMF branch to install from source; takes priority over `OASISLMF_VERSION` |
| `PYTEST_ARGS` | *(none)* | pytest | Extra arguments for pytest (`-vv` is always passed) |
| `OASISLMF_VERSIONS` | `[]` | benchmark | JSON array of versions to benchmark, one target each |
| `OASISLMF_BRANCHES` | `[]` | benchmark | JSON array of branches to benchmark, one target each |
| `OASISLMF_BASELINE_VERSION` | *(none)* | benchmark | Version to compare against, reused from `BENCHMARK_BUCKET` when stored; set with `OASISLMF_TEST_VERSION` in place of `OASISLMF_VERSIONS` — see [Baseline and test versions](#baseline-and-test-versions) |
| `OASISLMF_TEST_VERSION` | *(none)* | benchmark | Version that always runs live, even when stored; set with `OASISLMF_BASELINE_VERSION` |
| `BASELINE_AS_OF` | *(latest)* | benchmark | Compare against the `OASISLMF_BASELINE_VERSION` baseline that was current on a date (`2026-10-08`) or at a history stamp (`20261008-141200`), UTC — see [Comparing against an earlier baseline](#comparing-against-an-earlier-baseline) |
| `TESTS` | `[]` | benchmark | JSON array of test names, each run from `tests/<name>/oasislmf.json` — see [Tests](#tests) |
| `TESTS_PER_INSTANCE` | `separate` | benchmark | `separate` gives every test its own instance; `shared` runs a model's tests in turn on one instance per version — see [Sharing an instance between tests](#sharing-an-instance-between-tests) |
| `REPEATS` | `1` | benchmark | Run each live target this many times (1–10) on its instance and report medians and ranges — see [Repeating runs](#repeating-runs) |
| `RERUN_THRESHOLD` | `10` | benchmark | Rerun a live run once, on its instance, when its time is more than this percentage either way from its stored baseline's, and report the rerun; `0` turns it off — see [Rerunning a run far from its baseline](#rerunning-a-run-far-from-its-baseline) |
| `EXECUTION_MODE` | `parallel` | benchmark | `parallel` (up to eight instances at once) or `sequential` |
| `COMPARISON_TOLERANCE` | `0.005` | benchmark | Relative tolerance for numeric cells when diffing outputs (0.005 = 0.5%) |
| `BENCHMARK_BUCKET` | *(none)* | benchmark | `s3://bucket` holding versioned baseline outputs and metrics |
| `PUBLISH_BASELINE` | `False` | benchmark | `True` runs every version live and stores each successful run in `BENCHMARK_BUCKET`, moving what's there into its history — see [Stored S3 baselines](#stored-s3-baselines) |
| `PUBLISH_TEST_VERSION` | `False` | benchmark | `True` stores the `OASISLMF_TEST_VERSION` run in `BENCHMARK_BUCKET` after comparing it, while the baseline is still reused — see [Publishing the test version](#publishing-the-test-version) |

If neither `OASISLMF_VERSION` nor `OASISLMF_BRANCH` is set, the latest OasisLMF release on
PyPI is installed. `MAX_LIFETIME_HOURS` only records an end time on the instance tag; Alpaca
itself terminates the instance when the run finishes, and nothing reaps an instance on that
tag unless you run something in AWS that does.

### Faster downloads from S3

The instance's root volume is gp3, which on its own writes at 125 MiB/s. That limits how fast
a model can be copied onto it from S3: about 13 minutes for a 100 GB model, whatever the
instance type. Two optional settings speed that up, and leaving them out keeps everything
as it was:

* `DISK_THROUGHPUT` provisions the volume's throughput in MiB/s, from 125 to 750.
* `S3_MAX_CONCURRENT_REQUESTS` sets how many requests the AWS CLI on the instance makes to
  S3 at once (`aws configure set default.s3.max_concurrent_requests`), for every `aws s3`
  transfer there: the model download and, if `RESULT_DIRECTORY` is in S3, the results upload.
  The CLI's default is 10.

For example:

```json
"DISK_THROUGHPUT": 500,
"S3_MAX_CONCURRENT_REQUESTS": 32
```

A value outside gp3's limits is rejected as the config loads, before anything is created in
AWS. The instance type has an EBS bandwidth limit of its own (see each type's Amazon EBS
specifications in [Amazon EC2 instance type specifications](https://docs.aws.amazon.com/ec2/latest/instancetypes/ec2-instance-type-specifications.html)),
and smaller types can only exceed their baseline for a limited time, so throughput beyond
what the instance can take is paid for but not used. Throughput above gp3's free
125 MiB/s is charged per second while the instance runs; see
[Amazon EBS pricing](https://aws.amazon.com/ebs/pricing/).

A benchmark's reported time is the model run's own, so a faster download doesn't change it.
`DISK_THROUGHPUT` still can, since the model reads its files from the same volume, so the
benchmark's [like-for-like check](#like-for-like-check) flags runs where it differs.

## Running a model

When you have created your config file, to use it to perform an Oasis model run, simply
use the command

```
alpaca model <path-to-config>
```

to watch your instance be spun up and your results saved either back to your computer or
up in S3 depending on your configuration. The run's own output, including the
`COMPLETED: <step> in <seconds>s` lines OasisLMF reports per stage, is teed into
`runs/result.txt` so it comes back with the results.

While the model runs, the instance's memory use is sampled once a second into
`runs/memory.csv` (`timestamp`, `total_kib`, `used_kib`, `swap_used_kib`, `oom_kills`).
`used_kib` is memory the instance couldn't free without swapping, so the file cache isn't
counted, and `oom_kills` is the kernel's running count of processes it killed for running out
of memory. It covers every process OasisLMF starts, not just the first, and never affects the
run itself.

A run that exits non-zero fails the command rather than reporting success. Results are
downloaded either way, so a failed run's partial output and logs are still there to look at.

### Models that need setting up

Once the model is on the instance, Alpaca installs its Python dependencies from a
`requirements.txt` (or `requirements.in`) at its root, if there is one. A model that needs
more than Python packages, such as system libraries, native binaries at fixed paths or an
interpreter of its own, can also put a bash script called `alpaca_setup.sh` at its root.
Alpaca runs it once per instance with `bash alpaca_setup.sh < /dev/null 2>&1`, from the
model's root (the instance's home directory) and as the instance's default user, who can use
`sudo`. It runs after the requirements and before any run, for every command (`model`,
`pytest`, `api` and `benchmark`), so its time is never counted in a run's timings. If it
exits non-zero, nothing is run and the command fails, with the script's output (standard
error included) in the error and, in a benchmark, in the run's `failure.txt`. A model without
one is unaffected.

Nothing can answer a prompt, so the script's input is empty: keep it non-interactive, for
example `apt-get install -y` with `DEBIAN_FRONTEND=noninteractive`, as a command that asks a
question gets no answer and usually fails. Each command Alpaca runs on the instance gets a
fresh SSH shell, so an `export`, an activated virtual environment or a `cd` in the script
doesn't carry over to the run: install what the model needs to system paths, such as
`/usr/local/bin` or the system Python, or to fixed paths the model looks in. Under `api` the
script runs on the instance itself, not inside the Oasis docker workers that run the model
there: what it installs on the instance doesn't reach the workers, and only files it writes
into a directory the model's docker-compose mounts into them do.

## Running pytests

Simply use the command

```
alpaca pytest <path-to-config>
```

to do the same thing with any tests you have for a model. The repository is pulled to the
instance, pytest (plus hypothesis, mock and responses) is installed, and
`pytest . -vv $PYTEST_ARGS` is run with its output saved to a timestamped file under
`pytest_logs/`, which is what gets downloaded. A failing suite fails the command, so an
unattended run doesn't look green when it isn't; the logs come back either way.

## Running on the platform

For the platform run, your repo must either have a docker compose file or a deployment
bash script that will start your platform. When you have created your config, use the
command

```
alpaca api <path-to-config>
```

to create a platform in EC2 and do an API run. Alpaca installs Docker Engine, brings the
stack up (`docker compose up -d --build`, or `bash -e` for a `.sh` deploy script), polls
`http://localhost:8000/healthcheck/` until it answers or roughly five minutes pass, then runs
`oasislmf api run --server-url http://localhost:8000/` and moves
`analysis_1_output.tar.gz` into `runs/` to be downloaded.

## Benchmarking

```
alpaca benchmark <path-to-config>
```

A benchmark runs one or more models at several OasisLMF versions (or branches), then compares
them: how long each step took, and whether the outputs match. Use it to check that a new
OasisLMF release gives the same results as the last one, and whether it's faster or slower.

Two PDFs in `docs/` go with this section:

* [Alpaca workflow](docs/alpaca-model-run-workflow.pdf): diagrams of the model run and the
  benchmark, the config keys, and how to read the report and a failed run.
* [Benchmark config guide](docs/alpaca-benchmark-configs.pdf): fourteen ready-to-copy benchmark
  configs, one per common setup, each showing how many EC2 instances it launches.

### How a benchmark runs

1. **Build the targets.** Every model in `REPO_LOCATIONS` is paired with every version or
   branch to run (and every test in `TESTS`, if set). Each pairing is one *target*. Alpaca
   prints the list before it starts anything.
2. **Reuse stored results.** If `BENCHMARK_BUCKET` is set and a target's results are already
   stored there, they're downloaded instead of run, marked `(from S3)`.
3. **Run the rest on EC2.** Each target is an ordinary `alpaca model` run on its own instance,
   named `Alpaca {model} {version}` (e.g. `Alpaca PiWind 2.5.4`), and its results are
   downloaded into its own subfolder of `RESULT_DIRECTORY` (e.g. `./runs/PiWind-2.5.4`).
   With `TESTS_PER_INSTANCE` set to `shared`, a model's tests share one instance instead (see
   [Sharing an instance between tests](#sharing-an-instance-between-tests)).
4. **Record each run.** Alpaca reads the timings OasisLMF prints for each step from
   `result.txt`, and writes a `manifest.json` describing the run (see
   [Like-for-like check](#like-for-like-check)). A run that failed also gets a `failure.txt`
   (see [When a run fails](#when-a-run-fails)).
5. **Compare.** Within each model (and test), every run is compared with one reference run:
   step timings side by side, and the output files diffed.
6. **Report.** The report is printed and saved as `benchmark_report.txt` in
   `RESULT_DIRECTORY`.
7. **Publish (optional).** With `PUBLISH_BASELINE` on, each successful run is uploaded to
   `BENCHMARK_BUCKET`, with the report, so later benchmarks can reuse it.

The command exits with status 1 if any run failed, or 3 if every run worked but some outputs
differed, so a scheduled or CI benchmark doesn't look green when it isn't, and a scheduler can
flag changed numbers for review differently from a run that broke.

Because timings and outputs are read from the downloaded files, `RESULT_DIRECTORY` must be a
local path for a benchmark, not `s3://`.

`EXECUTION_MODE` is `parallel` by default: up to eight instances run at once, the rest
waiting for a slot. Mind your EC2 limits and spend. `sequential` runs one at a time, and is
the only mode in which `DEBUG` works (parallel runs switch it off).

### Choosing versions

There are two ways to say which OasisLMF versions to run:

* **`OASISLMF_VERSIONS`** (and/or `OASISLMF_BRANCHES`): a list of versions that are all
  equal peers. The quickest successful run becomes the reference. A version already stored in
  `BENCHMARK_BUCKET` is downloaded rather than run, so once every listed version is stored, a
  benchmark has nothing left to run.
* **`OASISLMF_BASELINE_VERSION` and `OASISLMF_TEST_VERSION`**: one version to compare
  against and one to test. The baseline is downloaded from `BENCHMARK_BUCKET` when it's
  stored there (and run live when it isn't). The test version **always** runs live, even if
  it's stored. The baseline is always the reference, whichever is faster.

```json
"OASISLMF_BASELINE_VERSION": "2.5.7",
"OASISLMF_TEST_VERSION": "2.5.8",
"BENCHMARK_BUCKET": "s3://my-benchmark-bucket"
```

Set both pair keys or neither, don't combine them with `OASISLMF_VERSIONS`, and don't set
them to the same version. `OASISLMF_BRANCHES` and `TESTS` work with either style.

### Testing the latest release

Set `OASISLMF_TEST_VERSION` to `"latest"` to test whichever OasisLMF release is newest on
PyPI, and `OASISLMF_BASELINE_VERSION` to `"previous"` to compare it with the release before
it. A scheduled benchmark then doesn't need its config edited after each release:

```json
"OASISLMF_BASELINE_VERSION": "previous",
"OASISLMF_TEST_VERSION": "latest",
"BENCHMARK_BUCKET": "s3://my-benchmark-bucket"
```

With 2.5.9 the newest release, that compares 2.5.9 against 2.5.8, using the stored 2.5.8
baseline when there is one, or running it live alongside 2.5.9 when there isn't.

* "Latest" means what `pip install oasislmf` would install: pre-releases and yanked releases
  are left out. The version it picked is logged and shown in the plan and report.
* An `OASISLMF_VERSIONS` entry can be `"latest"` too.
* "Previous" goes by version number, not release date: the highest release below the test
  version, so a 2.4.x maintenance release published after 2.5.9 is never picked. It works
  with a pinned test version too (`"previous"` with `"2.5.8"` compares against 2.5.7).
* Only `OASISLMF_BASELINE_VERSION` can be `"previous"`, and it can't be `"latest"`.
* If the latest release is the baseline version, there's nothing new to test, so the
  benchmark stops before launching anything and says so. It also stops if PyPI can't be
  reached.

### Tests

`TESTS` runs several tests of one model, typically the same model data with a different
event set or settings per test. Each entry names a directory under the model's `tests/`
folder, and that directory's `oasislmf.json` is what runs (in place of
`PATH_TO_OASISLMF_JSON`, which can't be set at the same time):

```json
"REPO_LOCATIONS": ["s3://my-bucket/MyModel"],
"TESTS": ["test_1", "test_2"],
"OASISLMF_VERSIONS": ["2.5.5", "2.5.7"]
```

Every model × test × version is its own target, so the example above has four. Tests are
only ever compared with the same test: `test_1` at 2.5.5 against `test_1` at 2.5.7, never
against `test_2`. The report has one section per test. Test names are case-sensitive and must
match the directory names exactly.

### Models in a shared repository

When one GitHub repository holds several models, each in its own folder, give the folder's link
as GitHub shows it, with a commit, tag or branch after `tree/`:

```json
"REPO_LOCATIONS": [
    "https://github.com/my-org/models/tree/0123456789abcdef0123456789abcdef01234567/flood",
    "https://github.com/my-org/models/tree/0123456789abcdef0123456789abcdef01234567/storm"
],
"TESTS": ["test_1"]
```

The instance fetches only that folder at that commit, not the whole repository or its history,
and the folder is then the model's top level, so `TESTS` and `PATH_TO_OASISLMF_JSON` are read
from inside it. The model is named after the repository and folder, here `models-flood`,
so it never shares a name, or stored baselines, with a model that has a repository of its own.
The commit isn't part of the name: moving the pin keeps comparing against the same baselines.

Pin a commit for regular benchmarks, so the model data only changes when you move the pin.
Use the full 40-character hash (GitHub won't fetch a shortened one); a branch whose name holds
a `/` can't be used, as the link can't show where it ends.

### Sharing an instance between tests

By default each target gets its own instance. Setting `"TESTS_PER_INSTANCE": "shared"` runs
all of a model's tests at one OasisLMF version on one instance instead: OasisLMF is installed
and the model pulled once, then each test runs in turn. The example above would launch 2
instances rather than 4 (or 1, if both tests at 2.5.5 are already stored in the bucket).

Everything after the run is still per test: each test downloads into its own folder, is
compared, published and stored on its own, and gets its own manifest. A test that fails
doesn't stop the ones after it.

So a later test isn't sped up by work an earlier test left behind, Alpaca clears the
instance's file cache and OasisLMF's compiled-code (Numba) cache before each test. Shared
runs are still recorded as `shared` in the manifest, and comparing one with a `separate`
run is flagged in the like-for-like check.

The trade-off is time: shared tests run one after another, so the instance runs for the sum
of their runtimes. Raise `MAX_LIFETIME_HOURS` if that's long. `shared` needs `TESTS`.

### Stored S3 baselines

`BENCHMARK_BUCKET` is an S3 bucket of earlier results, so a benchmark can reuse them instead
of paying to run them again. Each stored run lives under its model and version, plus its test
when `TESTS` is used:

```
PiWind/2.5.6/output/...                    # from PATH_TO_OASISLMF_JSON
PiWind/2.5.6/performance/result.txt
PiWind/2.5.6/performance/manifest.json
PiWind/2.5.6/performance/memory.csv
PiWind/2.5.6/benchmark_report.txt          # the report of the benchmark that published it
PiWind/2.5.6/published.json                # when it was published, and for which model, test and version
PiWind/test_1/2.5.6/output/...             # from TESTS
PiWind/test_1/2.5.6/performance/...
```

A result stored without a test is never reused for a test, or the other way round.

To store results, set `PUBLISH_BASELINE` to `true`. Every version target then runs live
(nothing is reused), and each one that succeeds is uploaded. Failed runs and branch targets
are never published (a branch has no version to store it under). It needs
`BENCHMARK_BUCKET` and at least one version.

Publishing never overwrites a stored result. Whatever was stored for that model, test and
version is first moved, files and layout unchanged, into a `history/` folder named after
when it was published:

```
PiWind/test_1/2.5.7/output/...                              # current: what benchmarks reuse
PiWind/test_1/2.5.7/benchmark_report.txt
PiWind/test_1/2.5.7/history/20261006-141200/output/...      # what it replaced
PiWind/test_1/2.5.7/history/20261006-141200/benchmark_report.txt
```

Benchmarks reuse the current result unless `BASELINE_AS_OF` picks an older one (see below); the history is there to read, or to
copy back if a republish turns out to be wrong. Nothing of the old result is left in the
current one, so a file the new run doesn't produce can't get mixed in with it. If the move
fails, nothing is published and the stored result is left as it was. Results stored before
this have no `published.json` or report, and are named after when their files were last
written.

### Comparing against an earlier baseline

With a baseline/test pair, `BASELINE_AS_OF` compares the test version against the baseline
as it was stored on a given date, rather than the latest one. It picks the result that was
current at the end of that day (UTC): the latest one published on or before it, whether
that's still the current result or has since moved into `history/`.

```json
"OASISLMF_BASELINE_VERSION": "2.5.7",
"OASISLMF_TEST_VERSION": "2.5.8",
"BENCHMARK_BUCKET": "s3://my-benchmark-bucket",
"BASELINE_AS_OF": "2026-10-08"
```

* Write the date as `YYYY-MM-DD`. A date like `8/10/26` is rejected, as it's ambiguous.
* To pick one exact result, give its history folder name instead, e.g. `20261006-141200`.
* Leave it unset to use the latest baseline, as before.
* It only applies to `OASISLMF_BASELINE_VERSION`; the test version always runs live. It needs
  `BENCHMARK_BUCKET` and can't be combined with `PUBLISH_BASELINE`.
* If a model or test has no result stored on or before that date, the benchmark stops before
  launching anything and says when the earliest stored one was published. History is only
  kept from the release that added it, so results replaced before then can't be picked.

The plan and the report show which result was used, e.g.
`PiWind 2.5.7 (baseline, from S3, 2026-10-06)`. The instance-type check still applies, so an
older result that ran on a different instance type is flagged as not like for like.

### Publishing the test version

`PUBLISH_BASELINE` runs every version live. With a baseline/test pair,
`"PUBLISH_TEST_VERSION": true` stores only the test version's run instead, once it's been
compared, so the next release can be compared against it without running it again:

```json
"OASISLMF_BASELINE_VERSION": "previous",
"OASISLMF_TEST_VERSION": "latest",
"BENCHMARK_BUCKET": "s3://my-benchmark-bucket",
"PUBLISH_TEST_VERSION": true
```

* The baseline is reused from `BENCHMARK_BUCKET` as normal (or run live when it isn't stored)
  and is never republished.
* Each model and test's test-version run is stored when it succeeds, whether or not its
  output matched the baseline's: it's what that release produces, and the report stored
  beside it records any difference. A failed run is never stored, and nor is a branch.
* Anything already stored for that version is moved into its history first, as with
  `PUBLISH_BASELINE`.
* It needs `BENCHMARK_BUCKET` and the baseline/test pair, and can't be combined with
  `PUBLISH_BASELINE`.

### Repeating runs

Run times on cloud instances vary from run to run, so one run can't tell a real slowdown from
noise. `"REPEATS": 3` runs each live target three times on its instance and reports the median:

```
- PiWind 2.5.8 (baseline): success (420s median of 3, range 394-503s)
- PiWind 2.5.9: success (466s median of 3, range 455-471s, +11.0% vs baseline, within run-to-run variation)
```

* The instance is set up once (OasisLMF installed, model pulled), then each repeat runs in
  turn with the file and compiled-code caches cleared, so each starts like a fresh instance.
  It costs more instance time, not more instances.
* Every step's time in the timing table is the median of the repeats.
* Each repeat samples its own memory, and peak memory is the median of the repeats' peaks, with
  their range (`peak memory 6.0 GiB of 16.0 GiB, median of 3, range 5.0 GiB-9.0 GiB`). Swap use
  and out-of-memory kills are flagged if any repeat had them.
* A change is marked **within run-to-run variation** when the two runs' ranges overlap. A
  stored baseline published without repeats counts as a single run.
* Each repeat's output is compared with the first run's. A repeat that differs is listed
  under "Repeat outputs" and fails the benchmark, like an output change between versions.
* The first run's results land where a single run's always do, and the later repeats under
  `repeats/2/`, `repeats/3/` beside them. Publishing stores every repeat's timings with the
  baseline (only the first run's output), so a benchmark reusing it gets its median and range.
  Each repeat's memory.csv is stored with its timings, under `performance/repeats/<number>/`.
* It applies to live targets only; a stored baseline keeps whatever it was published with. The
  like-for-like check flags runs with different repeats. The default, `1`, runs once as before.

### Rerunning a run far from its baseline

A single run that's much slower or faster than its stored baseline is often a one-off. When a
live run's time is more than `RERUN_THRESHOLD` (10% by default) either way from its stored
`OASISLMF_BASELINE_VERSION` baseline's, it runs once more on the same instance, with the caches
cleared, and the rerun is what's reported, compared and published:

```
Reruns (more than 10% either way from the stored baseline's time, so run once more on the same instance):
- PiWind 2.5.10: first run 260s (+30.2% vs baseline); the rerun is reported above, the first run is kept in runs/PiWind-2.5.10-first-run
```

* Only time triggers a rerun, and only against a baseline stored in `BENCHMARK_BUCKET`: it's
  downloaded before the live runs start, so each run can be checked while its instance is up.
* The first run's results are kept beside the rerun's, in `<result directory>-first-run`.
  If the rerun fails, the first run is reported instead.
* It doesn't apply with `REPEATS` above 1, which already reports a median. `0` turns it off.

### Reading the report

`benchmark_report.txt` starts with one line per run (status and runtime), then a list of
any failed runs, then one section per model (and test) containing:

* **Step timings**: one column per run, for every OasisLMF step. With a baseline/test pair,
  the baseline comes first and every other run shows its change from it, e.g.
  `212s, +16.3% vs baseline` (negative is faster). With `OASISLMF_VERSIONS`, runs are sorted
  quickest first and each shows how far behind the quickest it was. The
  `oasislmf.manager.interface` step is used as the run's runtime.
* **Output comparison**: each file in the runs' `output` directories is compared with the
  reference's. Identical files pass straight away. CSVs that differ are compared cell by cell,
  allowing numbers to differ by up to `COMPARISON_TOLERANCE` (relative, default `0.005`, i.e.
  0.5%), since sampling means two runs rarely give byte-identical losses. Any other
  difference, or a file only one run has, is reported.
* **Renamed output files**: a file only one run wrote doesn't fail the comparison on its own.
  If every file both runs wrote matches, the result is `PASS`, followed by an
  `Output files changed` list (`no longer written: ...`, `new: ...`), as when OasisLMF 2.5.10
  replaced `ri_inuring_priority_output_levels.json` with `reins_output_levels_summary.json`.
  Repeats of one run (`REPEATS`) must still write the same files.
* **Like-for-like check**: see below.

Peak memory is the most the whole instance had in use while the model ran (see
[Running a model](#running-a-model)), shown against the instance's total, e.g.
`peak memory 9.8 GiB of 15.3 GiB`. With a baseline/test pair it also shows the change from
the baseline, like the runtime. It includes the operating system's own share, which is the
same for runs on the same instance type and AMI, so compare runs the like-for-like check
passes. A result stored before memory was sampled shows `memory not recorded`. A run that
used swap, or had a process killed for running out of memory, is listed under
`Memory warnings:`, as either would explain a slow or failed run.

A group's comparison is skipped, with the reason given, when its baseline failed or fewer
than two of its runs succeeded. That never holds back another group.

### Like-for-like check

A timing difference only means something if the runs were set up the same way. Every run
writes a `manifest.json` next to its results recording:

* the instance type, AMI and region,
* the root volume's throughput (`DISK_THROUGHPUT`, or gp3's free 125 MiB/s when it isn't set),
* whether it ran on its own instance or a shared one (`TESTS_PER_INSTANCE`),
* SHA-256 checksums of the `oasislmf.json` it ran and of the analysis and model settings that
  file points to, taken on the instance just before the model runs. A file that doesn't exist
  is recorded as missing.

The manifest is stored with the results when they're published. At the end of each group the
report names anything that differs from the reference, e.g.
`instance type differs: t2.xlarge vs m5.xlarge`,
`model settings changed (meta-data/model_settings.json)` or
`tests per instance differs: separate vs shared`. Results stored before manifests existed are
reported as unchecked. A run that isn't like for like is only reported; it doesn't fail the
command.

### When a run fails

A failed run doesn't stop the others and is never published. Its folder in
`RESULT_DIRECTORY` gets a `failure.txt` with:

* the stage that failed (instance setup, model run, or downloading results),
* the error line that matters,
* any input file its `oasislmf.json` pointed at that doesn't exist,
* the failed command's full output.

The report lists every failed run before the comparisons:

```
Failed runs:
- MyModel test_1 2.5.8: failed during model run
    The path /home/ubuntu/tests/test_1/oasislmf.json (MDK config. JSON file) is indicated as preexisting but does not exist
    missing input file: tests/test_1/oasislmf.json
    details: ./runs/MyModel-test_1-2.5.8/failure.txt
```

At the very end, the console lists each `failure.txt` and the report's location, so there's
no need to go looking for them:

```
Benchmark finished with failures: see the report above.
Failure details:
- MyModel test_1 2.5.8: ./runs/MyModel-test_1-2.5.8/failure.txt
Full report: ./runs/benchmark_report.txt
Exiting with status 1.
```

## Results

`alpaca model` and `alpaca api` download `/home/ubuntu/runs`; `alpaca pytest` downloads
`/home/ubuntu/pytest_logs`. Either way the destination is `RESULT_DIRECTORY`, defaulting to
`./runs` next to where you ran Alpaca.

To keep the download to a sensible size, `fifo`, `static` and `work` directories are skipped
entirely, and of the `input` directory only `keys.csv` and `keys-errors.csv` are kept.
Everything else comes back.

If `RESULT_DIRECTORY` is an `s3://` location, the instance uploads the results itself with
`aws s3 cp` (creating the bucket if it doesn't exist) using the same exclusions, and nothing
is downloaded to your machine.

## Debug mode

Setting the optional config value `DEBUG` to `True`
steps through the run one command at a time. Before each command Alpaca
would normally run, you are shown it and asked what to do:

* **Enter** or **x** runs the command and moves on to the next one.
* **s** skips the command entirely.
* **t** terminates the instance and stops the run.
* **anything else** is run on the instance as a command of your own, after which you are
  asked about the same command again. Use this to look around the instance, fix something
  by hand, or try a variant of the command before letting the run continue. Your input
  reaches Alpaca but not the command, so anything that waits for input of its own (an
  editor, a password prompt, `top`) will hang with no way out but Ctrl-C.

Every command's output is streamed to your terminal in debug mode, including the ones that
are normally logged only at debug level. Note that the prompt starts at the very first
setup command, so you will step through the Python and OasisLMF install before reaching
your model run, and that a failing command does not stop the run as it otherwise would:
in debug mode it is up to you to decide whether to carry on. Debug mode needs a terminal
to read from, so it cannot be used for an unattended or CI run. It is also switched off
automatically for a `parallel` benchmark, where every target would prompt for input at once
on one terminal; set `EXECUTION_MODE` to `sequential` to step through a benchmark's targets.

## Development

```
pytest                                    # no AWS account needed (moto mocks EC2/S3)
pytest --cov --cov-report=term            # coverage, as CI reports it
flake8 --max-line-length 150              # PEP8 problems
ruff check .                              # docstring presence and Google-style formatting
autopep8 --diff --exit-code --recursive --max-line-length 150 --ignore E402 .
```

Both are enforced by GitHub Actions: `unittest.yml` runs pytest with coverage on Python
3.12, and `code-quality.yml` runs flake8, ruff and autopep8. `ruff.toml` is deliberately
docstring-only — flake8 and autopep8 cover PEP8 — and requires a docstring on every
function and method outside `tests/`.

The package is laid out as a thin CLI over a shared EC2 controller:

| Module | Responsibility |
| --- | --- |
| `alpaca/cli/` | Entry point, subcommand routing, `create-config` router, banner |
| `alpaca/inputs.py` | Every config key as a `(name, description, default)` tuple |
| `alpaca/config.py` | Interactive config creation, config loading and validation |
| `alpaca/remote_controller.py` | `RemoteController`: instance lifecycle, SSH over SSM, command execution, downloads |
| `alpaca/commands.py` | Shell commands shared by all run types (Python/OasisLMF install, S3 and GitHub transfer) |
| `alpaca/model/`, `alpaca/pytest/`, `alpaca/api/` | Per-run-type config lists, commands and entry point |
| `alpaca/benchmark/` | Target planning, threaded execution, timing, output comparison, S3 baselines, reporting |

`RemoteController` is a context manager, so the instance is always terminated on the way
out, exception or not:

```python
with RemoteController(config_file, REQUIRED_CONFIG_MODEL, OPTIONAL_CONFIG_MODEL) as rc:
    rc.upload_model(rc.config["REPO_LOCATION"])
    rc.run_commands(["mkdir runs", 'echo "hello world" > runs/file.txt'])
    rc.download_results()
```

## Notes

Alpaca is currently designed to be ran on instances using Ubuntu. This can be changed in
the future, but only Ubuntu instances will currently work due to the path /home/ubuntu
being used as a default.

Model repositories are cloned without authentication, so a private repo has to come from S3
rather than GitHub.

Alpaca is licensed under the BSD 3-Clause License; see `LICENSE`.

```
              04515                                           # # #
              2 52 3     x               x                       #   #
             1473173    x x             x x                       #   #
         75   44   2     x               x                        #   #
          41       13                                            #   #
              3    13           x                             # # #
   x          3     5          x x                      #
  x x        27     17          x             x        # #
   x        72      17                       x x     #     #
            75      11                        x     #       #         x
            3        464455444451                 #           #      x x
            2         27771771132  13            #             #      x
            2         3 73 37 5 37 715         #                 #
            2         3        711 7137       #                   #
            3         353435225157 735      #         OASIS         #
            12                     71      #           LMF           #
              3            732665  71    #                             #
               71  227 27   5  32  71   #                               #
               73  317 4    4  13  17 #                                   #
                3  317 4    4 713  2 #                                     #
                2  33772    4 713  4
                2 27371     4 373 17
                2 4 272     435 2 2
```
