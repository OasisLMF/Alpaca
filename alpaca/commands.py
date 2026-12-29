from alpaca.exceptions import OasisAlpacaConfigError
from urllib.parse import urlparse
import re


OASISLMF_REPO = "https://github.com/OasisLMF/OasisLMF.git"
OASISLMF_CLONE_DIR = "/tmp/oasislmf"


def setup_python_commands(oasislmf_version=None, oasislmf_branch=None, s3_max_concurrent_requests=None):
    """Generate commands to install Python, pip, AWS CLI, and OasisLMF.

    Args:
        oasislmf_version: Specific released version of OasisLMF to install (e.g., '2.0.0').
            Ignored when oasislmf_branch is given.
        oasislmf_branch: Branch of the OasisLMF repository to install from source.
        s3_max_concurrent_requests: How many requests the AWS CLI makes to S3 at once, see
            aws_s3_config_commands. None leaves the CLI's default.

    Returns:
        list[str]: Shell commands to execute in sequence.
    """
    commands = [
        "sudo apt-get update -y",
        "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y python3 python3-pip unzip curl",
        "curl \"https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip\" -o \"awscliv2.zip\"",
        "unzip awscliv2.zip",
        "sudo ./aws/install",
    ]
    commands.extend(aws_s3_config_commands(s3_max_concurrent_requests))
    commands.extend(oasislmf_install_commands(oasislmf_version, oasislmf_branch))
    return commands


def aws_s3_config_commands(max_concurrent_requests=None):
    """Generate commands to tune the instance's AWS CLI for S3 transfers.

    The setting is saved to the default profile of the instance's AWS CLI config, so it
    applies to every 'aws s3' transfer run there afterwards: the model download from S3 and
    any results upload to S3. Both of the CLI's transfer clients honour it (the classic one
    as its thread count, the CRT one as its connection count), and both otherwise default to
    10 requests at once.

    Args:
        max_concurrent_requests: How many requests to make to S3 at once. None leaves the
            CLI's default.

    Returns:
        list[str]: Shell commands to execute, empty when there's nothing to change.
    """
    if max_concurrent_requests is None:
        return []
    return [f"aws configure set default.s3.max_concurrent_requests {max_concurrent_requests}"]


def oasislmf_install_commands(oasislmf_version=None, oasislmf_branch=None):
    """Generate commands to install OasisLMF from a branch, a released version or latest.

    A branch takes priority over a version, and if neither is given the latest release on
    PyPI is installed.

    Args:
        oasislmf_version: Specific released version of OasisLMF to install (e.g., '2.0.0').
            Ignored when oasislmf_branch is given. If both are None, installs the latest.
        oasislmf_branch: Branch of the OasisLMF repository to install from source.

    Returns:
        list[str]: Shell commands to execute in sequence.
    """
    if oasislmf_branch:
        return [
            "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y build-essential python3-dev",
            "sudo pip install --upgrade pip setuptools wheel -qq",
            f"git clone --depth 1 --branch {oasislmf_branch} {OASISLMF_REPO} {OASISLMF_CLONE_DIR}",
            f"sudo pip install '{OASISLMF_CLONE_DIR}[extra]'",
            "oasislmf version",  # <- ensures errors on faulty download
        ]

    version = f"=={oasislmf_version}" if oasislmf_version else ""
    return [
        f"sudo pip install oasislmf{version} -qq",
        f"sudo pip install 'oasislmf[extra]{version}' -qq",
        "oasislmf version",
    ]


def download_from_s3_commands(s3_link):
    """Generate commands to download a model from an S3 bucket.
    Requires the EC2 instance to have an IAM role with S3 read permissions.

    Args:
        s3_link: S3 URI of the model (e.g., 's3://bucket-name/path/to/model').

    Returns:
        list[str]: Shell commands to execute.
    """
    commands = [
        f"aws s3 cp --recursive {s3_link} /home/ubuntu"
    ]
    return commands


GITHUB_FOLDER_LINK = re.compile(r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/tree/(?P<ref>[^/]+)(?:/(?P<folder>.*))?$")
FOLDER_CLONE_DIR = "_alpaca_model_repo"


def github_folder_link(link):
    """Split a link to a folder in a GitHub repository into its parts.

    A folder link is what GitHub shows when browsing a folder, such as
    'https://github.com/my-org/models/tree/main/flood', and lets one repository
    hold several models. The ref can be a branch, a tag or a full commit hash, but not one
    with a '/' in it, as the link can't say where such a ref ends and the folder begins.

    Args:
        link: A REPO_LOCATION or REPO_LOCATIONS entry.

    Returns:
        dict or None: 'repo_url' (the repository to clone), 'repo' (its name), 'ref' and
            'folder' (the path inside the repository, without slashes at either end), or
            None when the link isn't a GitHub folder link.

    Raises:
        OasisAlpacaConfigError: If the ref is a shortened commit hash, which GitHub won't
            fetch on its own, the ref or folder holds a quote, or the folder steps outside
            the repository.
    """
    match = GITHUB_FOLDER_LINK.match(link.strip())
    if not match:
        return None
    ref = match["ref"]
    folder = (match["folder"] or "").strip("/")
    if re.fullmatch(r"[0-9a-f]{7,39}", ref):
        raise OasisAlpacaConfigError(
            f"REPO_LOCATION '{link}' pins a shortened commit '{ref}': use the full 40-character commit hash, "
            f"a tag or a branch, as GitHub only fetches a commit by its full hash"
        )
    if "'" in ref + folder:
        raise OasisAlpacaConfigError(f"REPO_LOCATION '{link}' has a quote in its ref or folder, which isn't supported")
    if not folder or ".." in folder.split("/"):
        raise OasisAlpacaConfigError(f"REPO_LOCATION '{link}' doesn't name a folder inside the repository")
    repo = re.sub(r"\.git$", "", match["repo"])
    return {"repo_url": f"https://github.com/{match['owner']}/{repo}", "repo": repo, "ref": ref, "folder": folder}


def download_github_folder_commands(folder_link):
    """Generate commands to fetch one folder of a GitHub repository at a ref.

    Fetches only that commit (no history) and only the files in the folder, so a model in a
    repository of many models downloads just itself, then moves the folder's contents to the
    current directory, as for a whole repository.

    Args:
        folder_link: Parts of the link, as returned by github_folder_link.

    Returns:
        list[str]: Shell commands to execute.
    """
    repo = FOLDER_CLONE_DIR
    folder = f"{repo}/{folder_link['folder']}"
    return [
        f"rm -rf {repo}",
        f"git init -q {repo}",
        f"git -C {repo} remote add origin {folder_link['repo_url']}",
        f"git -C {repo} sparse-checkout init --cone",
        f"git -C {repo} sparse-checkout set '{folder_link['folder']}'",
        f"git -C {repo} fetch -q --depth 1 --filter=blob:none origin '{folder_link['ref']}'",
        f"git -C {repo} checkout -q FETCH_HEAD",
        f"test -d '{folder}' || {{ echo \"No folder '{folder_link['folder']}' in {folder_link['repo_url']} "
        f"at {folder_link['ref']}\"; exit 1; }}",
        f"find '{folder}' -mindepth 1 -maxdepth 1 -exec mv -t . {{}} +",
        f"rm -rf {repo}",
    ]


def download_from_github_commands(github_link):
    """Generate commands to clone a model repository from GitHub.

    Clones the repository and moves its contents to the current directory.
    Only works with public repositories (no authentication). A link to a folder in a
    repository fetches just that folder, see github_folder_link.

    Args:
        github_link: GitHub repository URL (e.g., 'https://github.com/org/repo'), or a
            folder link (e.g., 'https://github.com/org/repo/tree/main/Model').

    Returns:
        list[str]: Shell commands to execute.

    Raises:
        OasisAlpacaConfigError: If no repository name can be read from the link, or a
            folder link can't be used (see github_folder_link).
    """
    folder_link = github_folder_link(github_link)
    if folder_link:
        return download_github_folder_commands(folder_link)
    segments = [segment for segment in urlparse(github_link).path.split("/") if segment]
    if len(segments) < 2:
        raise OasisAlpacaConfigError(f"Could not read a repository name from REPO_LOCATION '{github_link}'")
    folder_name = re.sub(r"\.git$", "", segments[-1])
    commands = [
        f"git clone {github_link}",
        f"find {folder_name} -mindepth 1 -maxdepth 1 -exec mv -t . {{}} +"
    ]
    return commands


def upload_to_s3_commands(remote_link, s3_link):
    """Generate commands to upload model results to an S3 bucket, creating it if it doesn't exist.
    Requires IAM_INSTANCE_PROFILE config with a suitable role.

    Args:
        remote_link: Path on the EC2 instance containing results (e.g., '/home/ubuntu/runs').
        s3_link: Destination S3 URI (e.g., 's3://bucket-name/results').

    Returns:
        list[str]: Shell commands to execute.
    """
    bucket = s3_link.replace("s3://", "").split("/", 1)[0]

    commands = [
        f"aws s3 ls s3://{bucket} >/dev/null 2>&1 || aws s3 mb s3://{bucket}",  # noqa: E231
        download_only_important_command(remote_link, s3_link)
    ]
    return commands


def download_only_important_command(loc_from, loc_to):
    """Generate an S3 copy command to attain run files.

    Excluded directories:
        - */fifo/*
        - */static/*
        - */work/*
        - */input/*

    Included despite exclusions:
        - */input/keys.csv
        - */input/keys-errors.csv

    Args:
        loc_from: Source path (local or S3 URI).
        loc_to: Destination path (local or S3 URI).

    Returns:
        str: A single AWS CLI command string.
    """
    command = (
        "aws s3 cp --recursive "
        f"{loc_from} {loc_to} "
        "--exclude '*/fifo/*' "
        "--exclude '*/static/*' "
        "--exclude '*/work/*' "
        "--exclude '*/input/*' "
        "--include '*/input/keys.csv' "
        "--include '*/input/keys-errors.csv'"
    )
    return command


MODEL_SETUP_SCRIPT = "alpaca_setup.sh"


def model_setup_commands():
    """Generate a command running the model's own setup script, if it has one.

    For a model that needs more than Python packages before it can run, such as system
    libraries, native binaries at fixed paths or an interpreter of its own. The model puts a
    bash script called alpaca_setup.sh at its root. It runs once per instance, from the
    model's root, after the model is downloaded and its requirements are installed and before
    any run, so its time is never counted in a run's timings. It runs as the instance's
    default user, who can use sudo. A model without one is unaffected.

    The script's stdin is /dev/null, so a command in it that waits for input gets end of file
    and fails rather than waiting forever, as nothing over SSH ever answers. Its stderr goes
    into its stdout: RemoteController._ssh_logs_unimportant reads stdout to the end before it
    reads stderr, so a script writing more to stderr than the SSH channel's window holds would
    otherwise block. The error text still reaches the error raised for a failed setup, as that
    carries the command's stdout.

    Returns:
        list[str]: Shell commands to execute. The command exits with the script's status,
            so a setup that fails can stop the run before it starts.
    """
    return [
        f"if [ -f {MODEL_SETUP_SCRIPT} ]; then "
        f"  bash {MODEL_SETUP_SCRIPT} < /dev/null 2>&1; "
        "else "
        f"  echo 'No {MODEL_SETUP_SCRIPT} found'; "
        "fi"
    ]


def model_requirements_commands():
    """Generate commands to install model-specific Python dependencies.

    Returns:
        list[str]: Shell commands to execute. The command is a conditional
            that checks for requirements files and installs if present.
    """
    return [
        (
            "if [ -f requirements.txt ]; then "
            "  sudo python3 -m pip install -r requirements.txt; "
            "elif [ -f requirements.in ]; then "
            "  sudo python3 -m pip install -r requirements.in; "
            "else "
            "  echo 'No requirements.txt or requirements.in found'; "
            "fi"
        )
    ]
