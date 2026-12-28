variable "aws_region" {
  description = "Region to run in. us-east-1 is the price quoted in docs/AWS-RUNNER.md."
  type        = string
  default     = "us-east-1"
}

variable "project" {
  description = "Tag value and bucket-name prefix. Also what the destroy verifier looks for."
  type        = string
  default     = "mcp-gateway-scorecard"
}

variable "instance_type" {
  description = "One instance, one run. m7i.large (2 vCPU / 8 GiB) is the default; see docs/AWS-RUNNER.md for the alternatives and what they cost."
  type        = string
  default     = "m7i.large"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]*\\.[a-z0-9]+$", var.instance_type))
    error_message = "instance_type must look like m7i.large."
  }
}

variable "root_volume_gb" {
  description = "gp3 root volume. Docker images for the four gateways plus a build cache need roughly 8-10 GiB; 40 leaves room."
  type        = number
  default     = 40
}

variable "source_mode" {
  description = "Where the instance gets the repo. tarball (default): this config uploads a local archive to S3 and the instance extracts it, so no GitHub repository has to exist. git: the instance clones repo_url."
  type        = string
  default     = "tarball"

  validation {
    condition     = contains(["tarball", "git"], var.source_mode)
    error_message = "source_mode must be tarball or git."
  }
}

variable "repo_tarball_path" {
  description = "Local .tar.gz of the repo, used when source_mode = tarball. Uploaded to the results bucket and extracted on the instance. Relative paths resolve from this directory."
  type        = string
  default     = ""

  validation {
    condition     = var.repo_tarball_path == "" || can(regex("\\.(tar\\.gz|tgz|tar)$", var.repo_tarball_path))
    error_message = "repo_tarball_path must end in .tar.gz, .tgz or .tar."
  }
}

variable "repo_url" {
  description = "Git URL to clone. Only used when source_mode = git."
  type        = string
  default     = ""

  validation {
    condition     = var.repo_url == "" || can(regex("^(https://|git@|ssh://)", var.repo_url))
    error_message = "repo_url must be an https, ssh or git@ clone URL, or empty in tarball mode."
  }
}

variable "repo_ref" {
  description = "Branch or tag to check out. Only used when source_mode = git; a bare commit SHA does not work with git clone --branch."
  type        = string
  default     = "main"
}

variable "run_mode" {
  description = "harnesses = ./reproduce.sh, pilot = ./reproduce.sh --pilot, both = harnesses then pilot."
  type        = string
  default     = "both"

  validation {
    condition     = contains(["harnesses", "pilot", "both"], var.run_mode)
    error_message = "run_mode must be harnesses, pilot or both."
  }
}

variable "run_args" {
  description = "Arguments appended after the run_mode command, so one gateway or the positive control can be run instead of all of them. reproduce.sh already supplies --pilot for run_mode = pilot, so this is just the gateway id: \"control-stub\" for the positive control, or a measured gateway such as \"agentgateway\". Empty means every measured gateway. \"docker-mcp-gateway-control\" is the older control and is blocked upstream by docker/mcp-gateway issue 358, so its rows fail for that reason."
  type        = string
  default     = ""
}

variable "run_timeout_minutes" {
  description = "Per-phase wall-clock cap. The runner's own readiness (180s) and harness (900s) timeouts are per gateway and per harness, so a wedged gateway can otherwise run for hours."
  type        = number
  default     = 60
}

variable "ttl_minutes" {
  description = "Hard watchdog: the instance shuts itself down this many minutes after boot, no matter what. With instance_initiated_shutdown_behavior=terminate that is a full termination."
  type        = number
  default     = 180
}

variable "allow_unverified_adapters" {
  description = "Sets SCORECARD_ALLOW_UNVERIFIED_ADAPTERS. Off by default: the MCPSEC and mcp-attest adapters have never been executed end to end."
  type        = bool
  default     = false
}

variable "mock_drift_after" {
  description = "MOCK_MCP_DRIFT_AFTER for pilot test P10. 0 is off."
  type        = number
  default     = 0
}

variable "pilot_env_ssm_parameter" {
  description = "Optional SSM SecureString parameter holding a shell env file with the pilot identity tokens (ALICE_TOKEN, BOB_TOKEN, ...). Fetched at boot with decryption; never put those tokens in user_data."
  type        = string
  default     = ""
}

variable "results_retention_days" {
  description = "S3 lifecycle expiry for the results bucket, so a forgotten bucket does not keep objects forever."
  type        = number
  default     = 30
}

variable "bucket_name" {
  description = "Optional explicit bucket name. Empty means <project>-<random>."
  type        = string
  default     = ""
}

variable "results_prefix" {
  description = "Key prefix under the bucket. Empty means runs/<random suffix>, which is also what the terraform output reports."
  type        = string
  default     = ""
}

variable "key_name" {
  description = "Optional EC2 key pair for the documented scp fallback. Empty means no key and no SSH: results come back through S3."
  type        = string
  default     = ""
}

variable "ssh_cidr" {
  description = "CIDR allowed to reach port 22. Empty means no inbound rules at all. Use <your-ip>/32, never 0.0.0.0/0."
  type        = string
  default     = ""
}

variable "subnet_id" {
  description = "Optional subnet. Empty uses the default VPC's default subnet."
  type        = string
  default     = ""
}

variable "enable_ssm" {
  description = "Attach AmazonSSMManagedInstanceCore so you can open a shell with aws ssm start-session, without any inbound rule. Best effort: the agent is installed in user_data if the AMI does not ship it."
  type        = bool
  default     = true
}
