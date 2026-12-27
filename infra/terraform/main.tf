# One throwaway instance, one bucket, and nothing that survives it.
#
# What this creates:
#   - an Ubuntu 24.04 instance that installs Docker + Compose v2 + Python, gets the
#     repo (from S3 by default, or by cloning), runs ./reproduce.sh, uploads results
#     to S3 and powers itself off
#   - an S3 bucket for the results and for the source archive, with a lifecycle
#     expiry
#   - the source archive itself, uploaded from a local file path, so the repo never
#     has to exist on a git remote
#   - an instance role that can write to that bucket and (optionally) read one SSM
#     parameter for pilot identity tokens
#   - a security group with no inbound rules unless you ask for SSH
#
# What it deliberately does not create: a VPC, a NAT gateway, an Elastic IP, a
# load balancer, a CloudWatch log group, or any snapshot. Every one of those is a
# thing that can keep billing after the instance is gone.

data "aws_caller_identity" "current" {}

data "aws_vpc" "default" {
  count   = var.subnet_id == "" ? 1 : 0
  default = true
}

data "aws_subnets" "default" {
  count = var.subnet_id == "" ? 1 : 0

  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default[0].id]
  }
}

locals {
  suffix = random_id.suffix.hex
  name   = "${var.project}-${local.suffix}"

  # Everything Terraform creates carries these, which is what
  # scripts/destroy-and-verify.sh searches for if a destroy ever half-fails.
  tags = {
    Project   = var.project
    Purpose   = "throwaway MCP gateway scorecard runner"
    ManagedBy = "terraform"
    TTL       = "${var.ttl_minutes} minutes"
  }

  subnet_id = var.subnet_id != "" ? var.subnet_id : data.aws_subnets.default[0].ids[0]
  prefix    = var.results_prefix != "" ? var.results_prefix : "runs/${local.suffix}"

  # Where the repo archive lands when source_mode = tarball. Under the run prefix,
  # so it is covered by the same IAM statement and removed by force_destroy.
  repo_tarball_s3 = "${local.prefix}/source/repo.tar.gz"
}

# Canonical's own Ubuntu 24.04 image. 24.04 ships Python 3.12, which satisfies
# the runner's 3.10+ check without a deadsnakes PPA.
data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"]

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }

  filter {
    name   = "architecture"
    values = ["x86_64"]
  }
}

resource "random_id" "suffix" {
  byte_length = 4
}

# --------------------------------------------------------------------- S3 ----
# Results only. Nothing private is uploaded: the records carry image digests,
# host facts and harness output. The bucket is private and encrypted anyway.

resource "aws_s3_bucket" "results" {
  bucket        = var.bucket_name != "" ? var.bucket_name : local.name
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "results" {
  bucket = aws_s3_bucket.results.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "results" {
  bucket = aws_s3_bucket.results.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "results" {
  bucket = aws_s3_bucket.results.id

  rule {
    id     = "expire-run-artifacts"
    status = "Enabled"

    filter {}

    expiration {
      days = var.results_retention_days
    }
  }
}

data "aws_iam_policy_document" "deny_insecure_transport" {
  statement {
    sid    = "DenyInsecureTransport"
    effect = "Deny"

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    actions = ["s3:*"]

    resources = [
      aws_s3_bucket.results.arn,
      "${aws_s3_bucket.results.arn}/*",
    ]

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "results" {
  bucket = aws_s3_bucket.results.id
  policy = data.aws_iam_policy_document.deny_insecure_transport.json
}

# ---------------------------------------------------------------- source -----
# The default source is a local archive, not a remote. Terraform uploads it, the
# instance downloads and extracts it, and the repo never has to exist on GitHub
# for the study to run. `source_mode = "git"` swaps this for a clone.

resource "terraform_data" "source_check" {
  count = var.source_mode == "tarball" ? 1 : 0
  input = var.repo_tarball_path

  lifecycle {
    precondition {
      condition     = fileexists(var.repo_tarball_path)
      error_message = "source_mode is tarball but repo_tarball_path does not point at a file. Build one from the repo root with: git archive --format=tar.gz -o ../scorecard-src.tar.gz HEAD"
    }
  }
}

resource "aws_s3_object" "repo_tarball" {
  count = var.source_mode == "tarball" ? 1 : 0

  bucket = aws_s3_bucket.results.id
  key    = local.repo_tarball_s3

  # Conditional so a missing file is never evaluated in git mode; Terraform
  # evaluates resource arguments even when count is 0.
  source = var.source_mode == "tarball" ? var.repo_tarball_path : null
  etag   = var.source_mode == "tarball" ? filemd5(var.repo_tarball_path) : null

  content_type           = "application/gzip"
  server_side_encryption = "AES256"

  depends_on = [terraform_data.source_check]
}

# -------------------------------------------------------------------- IAM ----

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "runner" {
  name               = "${local.name}-runner"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "runner" {
  statement {
    sid    = "ListTheResultsBucket"
    effect = "Allow"

    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [aws_s3_bucket.results.arn]
  }

  statement {
    sid    = "ReadWriteThisRunPrefix"
    effect = "Allow"

    actions = [
      "s3:PutObject",
      "s3:AbortMultipartUpload",
      "s3:GetObject",
    ]

    # Same prefix, both directions: the instance reads its own source archive from
    # here and writes its results back. Nothing outside runs/<suffix>/ is reachable.
    resources = ["${aws_s3_bucket.results.arn}/${local.prefix}/*"]
  }

  dynamic "statement" {
    for_each = var.pilot_env_ssm_parameter == "" ? [] : [var.pilot_env_ssm_parameter]

    content {
      sid       = "ReadPilotEnvParameter"
      effect    = "Allow"
      actions   = ["ssm:GetParameter"]
      resources = ["arn:aws:ssm:${var.aws_region}:${data.aws_caller_identity.current.account_id}:parameter${startswith(statement.value, "/") ? statement.value : "/${statement.value}"}"]
    }
  }
}

resource "aws_iam_role_policy" "runner" {
  name   = "${local.name}-runner"
  role   = aws_iam_role.runner.id
  policy = data.aws_iam_policy_document.runner.json
}

resource "aws_iam_role_policy_attachment" "ssm" {
  count = var.enable_ssm ? 1 : 0

  role       = aws_iam_role.runner.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_instance_profile" "runner" {
  name = "${local.name}-runner"
  role = aws_iam_role.runner.name
}

# ------------------------------------------------------------ networking ----

resource "aws_security_group" "runner" {
  name_prefix = "${local.name}-"
  description = "Scorecard runner: no inbound by default, all outbound"
  vpc_id      = var.subnet_id != "" ? data.aws_subnet.chosen[0].vpc_id : data.aws_vpc.default[0].id

  dynamic "ingress" {
    for_each = var.ssh_cidr != "" && var.key_name != "" ? [1] : []

    content {
      description = "optional ssh for the scp fallback"
      from_port   = 22
      to_port     = 22
      protocol    = "tcp"
      cidr_blocks = [var.ssh_cidr]
    }
  }

  egress {
    description = "image pulls, apt, git, pip, S3 upload"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = local.name
  }

  lifecycle {
    create_before_destroy = true
  }
}

data "aws_subnet" "chosen" {
  count = var.subnet_id != "" ? 1 : 0
  id    = var.subnet_id
}

# -------------------------------------------------------------- instance ----

resource "aws_instance" "runner" {
  ami                    = data.aws_ami.ubuntu.id
  instance_type          = var.instance_type
  subnet_id              = local.subnet_id
  vpc_security_group_ids = [aws_security_group.runner.id]
  iam_instance_profile   = aws_iam_instance_profile.runner.name
  key_name               = var.key_name != "" ? var.key_name : null

  # A public IP is how the instance reaches Docker Hub, ghcr.io and S3. It costs
  # $0.005/hour while the instance exists and nothing once it is gone, because
  # this is the auto-assigned address, not an Elastic IP that outlives it.
  associate_public_ip_address = true

  # A shutdown from inside the instance is a termination, not a stop. This is
  # what makes "the run finishes and the box disappears" work without giving the
  # instance ec2:TerminateInstances.
  instance_initiated_shutdown_behavior = "terminate"

  monitoring = false

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2 only
    http_put_response_hop_limit = 1
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  # EC2 rejects user data over 16384 bytes and this bootstrap is past that, so it
  # goes in gzipped and base64-encoded. cloud-init unpacks gzip user data on
  # first boot; the limit applies to the compressed bytes.
  user_data_base64 = base64gzip(templatefile("${path.module}/user_data.sh.tftpl", {
    bucket                  = aws_s3_bucket.results.bucket
    prefix                  = local.prefix
    aws_region              = var.aws_region
    source_mode             = var.source_mode
    repo_tarball_key        = var.source_mode == "tarball" ? local.repo_tarball_s3 : ""
    repo_url                = var.repo_url
    repo_ref                = var.repo_ref
    run_mode                = var.run_mode
    run_args                = var.run_args
    run_timeout_minutes     = var.run_timeout_minutes
    ttl_minutes             = var.ttl_minutes
    allow_unverified        = var.allow_unverified_adapters ? "1" : "0"
    mock_drift_after        = var.mock_drift_after
    pilot_env_ssm_parameter = var.pilot_env_ssm_parameter
  }))

  # Editing the bootstrap should give you a new box, not a box running the old
  # script. Same for a new repo URL or ref.
  user_data_replace_on_change = true

  tags = {
    Name = local.name
  }

  depends_on = [
    aws_s3_bucket_policy.results,
    aws_iam_role_policy.runner,
    aws_s3_object.repo_tarball,
  ]
}
