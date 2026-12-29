from alpaca.config import load_config, validate_disk_config, validate_s3_config
from alpaca.exceptions import OasisAlpacaConfigError, OasisAlpacaError
from alpaca.utils import remove_start, _download_results
from alpaca.commands import (
    download_from_github_commands, download_from_s3_commands, upload_to_s3_commands, setup_python_commands, model_requirements_commands,
    model_setup_commands
)
import logging
import boto3
import paramiko
import time
import os
import codecs
from pathlib import Path

logger = logging.getLogger(__name__)


class RemoteController:
    """Controller for managing remote EC2 instances. Designed to be used as a context manager.

    Example:
        with RemoteController(config_file, REQUIRED_CONFIG, OPTIONAL_CONFIG) as rc:
            rc.upload_model(repo_location)
            rc.run_commands(["mkdir runs", 'echo "hello world" > runs/file.txt'])
            rc.download_results()

    Attributes:
        config (dict): Configuration dictionary loaded from JSON file and environment.
        session (boto3.Session): Session all AWS clients are created from, bound to the
            configured region and (optional) AWS_PROFILE.
        ec2 (boto3.client): AWS EC2 client for instance management.
        ssh (paramiko.SSHClient): SSH client for remote command execution, tunnelled over an
            SSM session using an ephemeral keypair (no static key ever touches disk).
        instance_id (str): The AWS instance ID of the created EC2 instance.
        public_ip (str): Public IP address of the running instance.
        availability_zone (str): Availability zone of the running instance, required to
            authorize the ephemeral SSH key via EC2 Instance Connect.
        debug (bool): Whether the DEBUG config value is set, in which case every command is
            confirmed at the prompt before it runs. Off unless DEBUG is 'True', given either
            as a string or as a JSON boolean.
        terminated (bool): Whether the instance has already been terminated, so that a second
            shutdown does not report terminating it again.

    Raises:
        OasisAlpacaConfigError: If required configuration keys are missing.
        OasisAlpacaError: If instance setup or SSH connection fails.
    """

    def __init__(self, config_file, required_config=[], optional_config=[]):
        """Initialize the RemoteController with configuration.

        Args:
            config_file: Path to a JSON configuration file containing AWS and run settings,
                or an already-loaded config dict.
            required_config: List of tuples (key, description, default) for required config keys.
                If a required key is missing from the config file, it will be read from
                the environment variable ALPACA_{key}. Raises error if still not found.
            optional_config: List of tuples (key, description, default) for optional config keys.
                These are loaded from environment variables if not present in config file.

        Raises:
            OasisAlpacaConfigError: If any required configuration key is missing from both
                the config file and environment variables, or a value is out of range
                (SSH_MAX_RETRIES, or the disk and S3 settings checked by validate_disk_config
                and validate_s3_config).
        """
        self.config = load_config(config_file, required_config, optional_config)
        self.session = None
        self.ec2 = None
        self.ssh = None
        self.instance_id = None
        self.public_ip = None
        self.availability_zone = None
        self.terminated = False
        # Set up log levels for all modules
        log_level_str = self.config.get("LOG_LEVEL", "INFO").upper()
        log_level = getattr(logging, log_level_str, logging.INFO)
        logging.getLogger("alpaca").setLevel(log_level)
        logging.getLogger("botocore").setLevel(log_level)
        logging.getLogger("paramiko").setLevel(log_level)
        logging.getLogger("urllib3").setLevel(log_level)
        if self.config.get("SSH_MAX_RETRIES", 60) < 1:
            raise OasisAlpacaConfigError(f"SSH_MAX_RETRIES must be at least 1, got '{self.config['SSH_MAX_RETRIES']}'")
        validate_disk_config(self.config)
        validate_s3_config(self.config)
        # Debug
        self.debug = self.config.get("DEBUG", False)
        if self.debug:
            logger.info("Running in debug mode")

    def __enter__(self):
        """Sets up the EC2 instance by calling self.setup_instance.

        Returns:
            RemoteController: Controller ready for command execution.
        """
        self.setup_instance()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        """Exit the context manager, ensuring instance cleanup. Terminates the EC2 instance and
        closes SSH connection, regardless of whether an exception occurred.

        Args:
            exc_type: Exception type if an exception was raised, None otherwise.
            exc_value: Exception value if an exception was raised, None otherwise.
            traceback: Traceback object if an exception was raised, None otherwise.

        Returns:
            None: Exceptions are not suppressed.
        """
        self.shutdown()
        if exc_type is not None:
            logger.debug("Exiting after an exception", exc_info=(exc_type, exc_value, traceback))

    def setup_instance(self):
        """Create and configure the EC2 instance for model execution.

        1. Creates an EC2 client for the configured AWS region
        2. Launches a new EC2 instance with the specified configuration
        3. Waits for the instance to reach 'running' state
        4. Waits for the instance's SSM Agent to register
        5. Establishes an SSH connection over SSM (with retries)
        6. Installs Python, the AWS CLI (with S3_MAX_CONCURRENT_REQUESTS applied when set) and
           OasisLMF on the EC2 instance.

        Raises:
            OasisAlpacaError: If any step in the setup process fails.
        """
        try:
            self.ec2 = self._aws_client("ec2")
            self.instance_id = self._create_instance()
            self.public_ip = self._wait_for_instance()
            self._wait_for_ssm_registration()
            self.ssh = self._wait_for_ssh()
            self.run_commands(setup_python_commands(
                self.config.get('OASISLMF_VERSION', None),
                self.config.get('OASISLMF_BRANCH', None),
                self.config.get('S3_MAX_CONCURRENT_REQUESTS', None)
            ), check=True)
        except KeyboardInterrupt:
            # Ctrl c here will skip shutdown as it is differently cased to exception
            self.shutdown()
        except Exception as e:
            self.shutdown()
            raise OasisAlpacaError(f"Error during instance setup: {e}")

    def shutdown(self):
        """Terminates the EC2 instance and close all connections.
        Called automatically when exiting the context manager. Safe to call more than once,
        as it happens when the instance is terminated from the debug prompt and the error
        that stops the run then unwinds through the context manager.
        """
        if self.ssh:
            self.ssh.close()
        if not self.instance_id or not self.ec2 or self.terminated:
            return
        logger.info(f"Terminating instance {self.instance_id}")
        self.ec2.terminate_instances(InstanceIds=[self.instance_id])

        waiter = self.ec2.get_waiter("instance_terminated")
        waiter.wait(InstanceIds=[self.instance_id])

        self.terminated = True
        logger.info("Instance terminated.")

    def run_commands(self, commands, log_condition=None, check=False):
        """Execute shell commands on the remote EC2 instance via SSH.

        In debug mode each command is handed to self._debug_exec_command instead, so that it
        is confirmed, skipped or replaced at the prompt. Output is always streamed there, and
        log_condition and check are not applied, as the exit status of whatever the user chose
        to run is theirs to judge.

        Args:
            commands: List of shell command strings to execute sequentially.
            log_condition: Optional callable(cmd) -> bool that determines whether
                a command's output should be streamed in real-time (True) or
                logged only at debug level after completion (False).
                Defaults to logging all commands at debug level.
            check: Stop at the first command that exits non-zero and raise, including
                its output in the error. Off by default, so a failing command is only
                logged and the remaining commands still run.

        Raises:
            OasisAlpacaError: If check is set and a command exits non-zero, or if the
                instance is terminated from the debug prompt.
        """
        log_condition = log_condition or (lambda cmd: False)
        for cmd in commands:
            if self.debug:
                self._debug_exec_command(cmd)
                continue

            logger.info(f"Executing: {cmd}")
            needs_logs = log_condition(cmd)
            stdin, stdout, stderr = self.ssh.exec_command(cmd, get_pty=needs_logs)

            if needs_logs:
                output = self._ssh_logs_important(stdout)
            else:
                output = self._ssh_logs_unimportant(stdout, stderr)

            if check:
                exit_status = stdout.channel.recv_exit_status()
                if exit_status != 0:
                    raise OasisAlpacaError(f"Command failed with exit status {exit_status}: {cmd}\n{output}")

    def upload_model(self, repo_location):
        """Download and set up an OasisLMF model on the EC2 instance.
        After downloading, installs any Python requirements from requirements.txt, then runs
        the model's alpaca_setup.sh if it has one (see model_setup_commands).

        Args:
            repo_location: URL of the model source. Either a GitHub URL
                (e.g., 'https://github.com/org/repo') or S3 URI
                (e.g., 's3://bucket/path').

        Raises:
            OasisAlpacaConfigError: If repo_location is neither, as nothing would be
                downloaded and the run would fail much later against an empty directory.
            OasisAlpacaError: If the model's alpaca_setup.sh fails, so a model that can't
                be set up isn't run.
        """
        if 'github.com' in repo_location:
            self.run_commands(download_from_github_commands(repo_location))
        elif repo_location.startswith("s3"):
            self.run_commands(download_from_s3_commands(repo_location))
        else:
            raise OasisAlpacaConfigError(f"REPO_LOCATION must be a GitHub URL or an s3:// URI, got '{repo_location}'")
        self.run_commands(model_requirements_commands())
        self.run_commands(model_setup_commands(), check=True)

    def download_results(self, from_path=None, to_path=None):
        """Download model execution results from the EC2 instance.

        Args:
            from_path: Path on the EC2 instance to download from.
                Defaults to '/home/ubuntu/runs'.
            to_path: Destination for results. Can be:
                - Local filesystem path (e.g., './results')
                - S3 URI (e.g., 's3://bucket/results')
                Defaults to './runs' in the current working directory.
        """
        logger.info("Starting download of results folder")
        if from_path is None:
            from_path = "/home/ubuntu/runs"

        if to_path and "s3://" in to_path:
            return self.run_commands(upload_to_s3_commands(from_path, to_path))
        if to_path is None:
            to_path = Path(os.getcwd()) / "runs"
        sftp = self.ssh.open_sftp()
        try:
            _download_results(sftp, Path(from_path), Path(to_path))
        except FileNotFoundError:
            raise OasisAlpacaError(f"Nothing to download: {from_path} does not exist on the instance")
        logger.info("Download complete")

    def _aws_client(self, service):
        """Create a boto3 client for the given service from the controller's session.

        Every AWS call is made through a single session so that boto3 and the SSM tunnel
        built by _ssm_proxy_command always resolve the same credentials. Creating clients
        with boto3.client directly would leave AWS_PROFILE applying only to the tunnel,
        so the instance would be created and polled under the default profile.

        Args:
            service: Name of the AWS service to create a client for, e.g. 'ec2'.

        Returns:
            botocore.client.BaseClient: Client bound to the configured region and profile.
        """
        if self.session is None:
            self.session = boto3.Session(
                profile_name=self.config.get("AWS_PROFILE") or None,
                region_name=self.config.get("AWS_REGION", 'eu-west-1')
            )
        return self.session.client(service)

    def _create_instance(self):
        """Launch a new EC2 instance with the configured settings.

        The root volume is gp3. DISK_THROUGHPUT is only passed to AWS when it's set (and was
        checked against gp3's limits by validate_disk_config as the config loaded), so without
        it the volume gets gp3's free 125 MiB/s.

        Returns:
            str: The instance ID of the newly created EC2 instance.
        """
        ebs = {
            "VolumeSize": self.config.get("DISK_GB", 100),
            "VolumeType": "gp3",
            "DeleteOnTermination": True
        }
        if self.config.get("DISK_THROUGHPUT") is not None:
            ebs["Throughput"] = self.config["DISK_THROUGHPUT"]
        ec2_kwargs = {
            "ImageId": self.config["AMI_ID"],
            "InstanceType": self.config.get("INSTANCE_TYPE", "t3.medium"),
            "MinCount": 1,
            "MaxCount": 1,
            "NetworkInterfaces": [
                {
                    "DeviceIndex": 0,
                    "SubnetId": self.config["SUBNET_ID"],
                    "Groups": [self.config["SECURITY_GROUP_ID"]],
                    "AssociatePublicIpAddress": True
                }
            ],
            "TagSpecifications": [
                {
                    "ResourceType": "instance",
                    "Tags": [
                        {"Key": "Name", "Value": self.config.get("EC2_NAME", "Alpaca")},
                        {"Key": "ALPACA_END_TIME", "Value": str(time.time() + self.config.get("MAX_LIFETIME_HOURS", 2) * 60 * 60)}
                    ]
                }
            ],
            "BlockDeviceMappings": [
                {
                    "DeviceName": "/dev/sda1",
                    "Ebs": ebs
                }
            ],
            "IamInstanceProfile": {
                'Name': self.config["IAM_INSTANCE_PROFILE"]
            }
        }

        resp = self.ec2.run_instances(**ec2_kwargs)

        instance_id = resp["Instances"][0]["InstanceId"]
        logger.info(f"Instance launched: {instance_id}")
        return instance_id

    def _wait_for_instance(self):
        """Wait for the EC2 instance to reach 'running' state and get its IP and availability zone.

        Returns:
            str: The public IP address of the running instance.
        """
        logger.info("Waiting for instance to enter 'running' state")
        waiter = self.ec2.get_waiter("instance_running")
        waiter.wait(InstanceIds=[self.instance_id])

        desc = self.ec2.describe_instances(InstanceIds=[self.instance_id])
        instance = desc["Reservations"][0]["Instances"][0]
        public_ip = instance.get("PublicIpAddress")
        self.availability_zone = instance["Placement"]["AvailabilityZone"]

        if public_ip:
            logger.info(f"Instance public IP: {public_ip}")
        else:
            logger.info("No public IP")
        return public_ip

    def _wait_for_ssm_registration(self):
        """Wait for the instance's SSM Agent to register, with retries.

        Reaching EC2 'running' state only means the VM has booted, not that the SSM Agent has
        started and registered yet. Waiting for that here avoids racing doomed SSH-over-SSM
        connection attempts against an agent that isn't ready.

        Raises:
            OasisAlpacaError: If the instance doesn't register with SSM after SSH_MAX_RETRIES
                attempts (default: 60 retries = 3 minutes).
        """
        logger.info("Waiting for SSM Agent to register")
        ssm = self._aws_client("ssm")

        max_retries = self.config.get("SSH_MAX_RETRIES", 60)
        retry_count = 0

        while retry_count < max_retries:
            resp = ssm.describe_instance_information(Filters=[{"Key": "InstanceIds", "Values": [self.instance_id]}])
            if any(info["PingStatus"] == "Online" for info in resp["InstanceInformationList"]):
                logger.info("SSM Agent registered")
                return
            retry_count += 1
            if retry_count >= max_retries:
                raise OasisAlpacaError(f"Instance did not register with SSM after {max_retries} attempts")
            time.sleep(3)

    def _wait_for_ssh(self):
        """Establish an SSH connection to the instance tunnelled entirely over SSM, with retries.

        No static key ever touches disk. A fresh keypair is generated in memory for this run,
        and its public half is (re-)authorized on the instance for 60 seconds via EC2 Instance
        Connect before each connection attempt. The transport never opens a direct TCP connection
        to the instance; it is proxied through 'aws ssm start-session --document-name
        AWS-StartSSHSession', so no inbound port 22 rule is required on the security group.

        Returns:
            paramiko.SSHClient: Connected SSH client

        Raises:
            OasisAlpacaError: If connection fails after SSH_MAX_RETRIES attempts
                (default: 60 retries = 3 minutes).
        """
        logger.info("Waiting for SSH over SSM")
        instance_connect = self._aws_client("ec2-instance-connect")
        key = paramiko.RSAKey.generate(2048)
        public_key = f"{key.get_name()} {key.get_base64()}"

        max_retries = self.config.get("SSH_MAX_RETRIES", 60)
        retry_count = 0

        while retry_count < max_retries:
            proxy = None
            ssh = None
            try:
                instance_connect.send_ssh_public_key(
                    InstanceId=self.instance_id,
                    InstanceOSUser="ubuntu",
                    SSHPublicKey=public_key,
                    AvailabilityZone=self.availability_zone,
                )
                proxy = paramiko.ProxyCommand(self._ssm_proxy_command())
                ssh = paramiko.SSHClient()
                ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                ssh.connect(self.instance_id, username="ubuntu", pkey=key, sock=proxy, timeout=15)
                return ssh
            except Exception as e:
                # Tear down a failed attempt's SSM session/subprocess before retrying, otherwise
                # every retry leaks a background Transport thread and an "aws ssm start-session" process.
                for closeable in (ssh, proxy):
                    if closeable is not None:
                        try:
                            closeable.close()
                        except Exception:
                            logger.debug("Ignoring error while tearing down failed SSH attempt", exc_info=True)
                retry_count += 1
                if retry_count >= max_retries:
                    raise OasisAlpacaError(f"Failed to establish SSH-over-SSM connection after {max_retries} attempts: {e}")
                time.sleep(3)

    def _ssm_proxy_command(self):
        """Build the ProxyCommand used to tunnel the SSH connection through an SSM session.

        Returns:
            str: Shell command that starts an SSM session forwarding to the instance's port 22.
        """
        region = self.config.get("AWS_REGION", 'eu-west-1')
        command = (
            f"aws ssm start-session --target {self.instance_id} "
            f"--document-name AWS-StartSSHSession --parameters 'portNumber=22' --region {region}"
        )
        profile = self.config.get("AWS_PROFILE")
        if profile:
            command += f" --profile {profile}"
        return command

    def _ssh_logs_important(self, stdout):
        """Stream command output in real-time for important commands.

        Args:
            stdout: Paramiko ChannelFile for standard output. Standard error is combined into
                it rather than read separately, so that the two interleave as they would in a
                terminal.

        Returns:
            str: The streamed output, for reporting alongside a non-zero exit status.
        """
        stdout.channel.set_combine_stderr(True)
        decoder = codecs.getincrementaldecoder("utf-8")()
        lines = []
        while not stdout.channel.exit_status_ready() or stdout.channel.recv_ready():
            if stdout.channel.recv_ready():
                chunk = stdout.channel.recv(4096)
                data = decoder.decode(chunk)
                for line in data.splitlines():
                    line = remove_start(line)
                    if line:
                        logger.info(line)
                        lines.append(line)
            else:
                time.sleep(1)
        return "\n".join(lines)

    def _ssh_logs_unimportant(self, stdout, stderr):
        """Log command output after completion. Non-error output is only logged at the debug level.

        Args:
            stdout: Paramiko ChannelFile for standard output.
            stderr: Paramiko ChannelFile for standard error.

        Returns:
            str: The command output, for reporting alongside a non-zero exit status. Both
                streams are included, as tools such as pip report failures on stdout.
        """
        out = stdout.read().decode("utf-8").strip()
        err = stderr.read().decode("utf-8").strip()
        if out:
            logger.debug(out)
        if err:
            logger.warning(err)
        return "\n".join(stream for stream in (out, err) if stream)

    def _debug_exec_command(self, cmd):
        """Allows the user to run, skip or make a new command.

        The prompt repeats until the command is either run or skipped, so any number of
        commands of the user's own can be run against the instance in between.

        Args:
            cmd: The command Alpaca would run next, offered as the default choice.

        Raises:
            OasisAlpacaError: If the user terminates the instance, so that the run stops
                rather than sending later commands over the closed connection.
        """
        done = False
        while not done:
            response = input(f"Next command: {cmd}\n"
                             "Enter or x to execute, s to skip, t to terminate instance, or any other input to run as a command\n")
            if response.lower() in ["", "x"]:
                stdin, stdout, stderr = self.ssh.exec_command(cmd)
                done = True
            elif response.lower() == "s":
                break
            elif response.lower() == "t":
                self.shutdown()
                raise OasisAlpacaError("Forced shutdown")
            else:
                # A command of the user's own gets a pty, as tools reporting progress or
                # colour check for a terminal and behave differently without one. A command
                # that waits for input still hangs, as nothing reaches its stdin.
                stdin, stdout, stderr = self.ssh.exec_command(response, get_pty=True)
            self._ssh_logs_important(stdout)
