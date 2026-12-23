# Running the scorecard on a throwaway AWS VM

The suite needs a Docker daemon, a Docker socket for one of the gateways, and
about 10 GiB of disk. A laptop works. So does one instance that exists for an
hour, uploads its results and deletes itself. This is the second option.

Everything here is Terraform plus cloud-init in [`infra/terraform/`](../infra/terraform/).
Nothing in this document was executed against a real AWS account while it was
written: there were no credentials, and spending the user's money is not a thing
this repo does on its own. The prices below were read from AWS's own published
price data on 2026-12-20; the runtime is an estimate built from image sizes and
the runner's own timeouts, and it is labelled as one.

## Commands

The repository does not have to exist anywhere but this machine. The default
source is a local archive that Terraform uploads to the run's S3 bucket; the
instance downloads and extracts it. No GitHub repository, no public URL, no
credential for the clone.

From the repository root:

```bash
git archive --format=tar.gz -o ../scorecard-src.tar.gz HEAD   # 1. pack the tree

cd infra/terraform
cp terraform.tfvars.example terraform.tfvars                   # 2. points at ../../scorecard-src.tar.gz
$EDITOR terraform.tfvars                                       #    adjust if you like
terraform init                                                 # 3.
terraform plan                                                 # 4. expect: 1 instance, 1 bucket, 1 tarball object, 1 role, 1 SG
terraform apply                                                # 5.
```

Watch it without opening a port:

```bash
terraform output -raw follow_logs | bash    # user_data output via the EC2 console
terraform output -raw results_url           # S3 console
```

### Where the live log is

The bootstrap stamps every line it prints with a UTC time, writes it to
`/var/log/scorecard-run.log` on the instance, and copies that file to S3 every
30 seconds while the run is still going:

```bash
aws s3 cp "s3://$(terraform output -raw s3_bucket)/$(terraform output -raw s3_prefix)/logs/scorecard-run.log" - | tail -50
```

The first copy appears in S3 within about a minute of boot, as soon as the AWS
CLI is installed (the bootstrap installs it first, before anything else, for
exactly this reason), and the object is refreshed on every exit path. It is
written and uploaded alongside `run-meta/status.json`, which records the phase
the run reached, every exit code and a one-line reason, so a run that dies still
says what happened. If a run leaves nothing at all in the bucket, the bootstrap
never got as far as installing the AWS CLI: read the console log instead.

If the CLI is missing altogether the log and the status object still go up: the
bootstrap signs its own PUT with curl and the instance profile credentials from
IMDS. `run-meta/status.json` records `aws_cli.present`, `aws_cli.source` and the
version, so a box that never got a working CLI says so in the bucket instead of
just leaving it empty.

Collect the results:

```bash
terraform output -raw download_results | bash
# then open: aws-run-artifacts/runs/<suffix>/dist/index.html
```

Destroy, with a sweep that proves nothing is left:

```bash
infra/terraform/scripts/destroy-and-verify.sh
```

### Which steps need AWS credentials

| Step | Needs |
|---|---|
| `git archive` | nothing. No account, no network. |
| `cp terraform.tfvars.example`, editing it | nothing. |
| `terraform init` | nothing (downloads providers from HashiCorp's registry). |
| `terraform plan` | **yes**: it resolves the Ubuntu AMI, the default VPC and the caller identity, so it authenticates. |
| `terraform apply` | **yes**: creates the instance, bucket, role and security group, and uploads the archive, so the identity running Terraform needs `s3:PutObject` on that new bucket. |
| `terraform output`, the console log, S3 | **yes**. |
| `destroy-and-verify.sh` | **yes**: it syncs results from S3, destroys, then sweeps. |

Credentials can come from `AWS_PROFILE`, `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`,
or `aws sso login`. Nothing here stores them: `terraform.tfvars` holds no secrets,
and the instance gets a role, not a key.

### Two source modes

| `source_mode` | How the repo reaches the box | Needs |
|---|---|---|
| `tarball` (default) | Terraform uploads the archive to `s3://<bucket>/<prefix>/source/repo.tar.gz`; the instance downloads it, records its sha256 in the manifest, extracts it, and finds `reproduce.sh` whether the archive has a top-level directory or not | a local file |
| `git` | the instance runs `git clone --depth 1 --branch <repo_ref> <repo_url>` | a publicly readable repository |

```hcl
# terraform.tfvars, the alternative
source_mode = "git"
repo_url    = "https://github.com/<owner>/mcp-gateway-scorecard.git"
repo_ref    = "main"
```

The git path is unauthenticated on purpose. A URL with an embedded token would
work and would also put that token in the instance's user_data, the console log
and the S3 log upload, which is worse than not using it.

Both modes end in the same place: `/opt/mcp-gateway-scorecard` with a
`reproduce.sh` in it.

## What a run does

1. Ubuntu 24.04 boots, cloud-init runs `user_data.sh.tftpl` as root. EC2 rejects
   user data over 16384 bytes and the rendered bootstrap is about 32 KB, so
   `main.tf` passes it as `user_data_base64 = base64gzip(...)`: 14564 bytes
   base64-encoded, 1820 bytes of headroom left, and cloud-init unpacks gzip user
   data on first boot. That headroom is now the tightest thing about this file:
   check it before adding to the bootstrap.
2. It schedules `shutdown -h +<ttl_minutes>` first, before anything else.
3. It installs Docker CE with the Compose v2 plugin from Docker's apt repo, plus
   `python3` (3.12 on noble), `python3-venv`, git and jq. The AWS CLI comes from
   AWS's own v2 zip rather than apt: Ubuntu 24.04 ships no `awscli` package
   (22.04 did), and every upload depends on the CLI, so the zip is the primary
   route and apt is only a fallback.
4. It gets the repo into `/opt/mcp-gateway-scorecard`: by default it downloads
   the archive Terraform uploaded to S3, records its sha256, extracts it and
   locates `reproduce.sh`; with `source_mode = "git"` it clones `repo_url`
   instead.
5. It installs the harness. mcp-attest is a PyPI package and Ubuntu 24.04 refuses
   a bare `pip install` (PEP 668), so it goes into `/opt/mcp-attest-venv` at the
   version `requirements.txt` pins (1.3.2). The console script is linked into
   `/usr/local/bin` and the venv's bin is prepended to PATH, because the runner
   finds the harness with `shutil.which()`. Its version and path go into
   `status.json`, so a wall of not-run rows carries its own explanation.
6. It brings up the test IdP and mints the pilot's identities. `./reproduce.sh
   --env-only` writes the generated secrets into `.env` (the ContextForge ones
   and the IdP's signing key), `tests/idp/mint.py` signs the identity set into
   `/opt/idp.env` (mode 0600), the `test-idp` image is built and started, and a
   minted token is verified against the published JWKS before the run phase. The
   set is exported into the runner's environment; a variable already set from SSM
   is kept, so one gateway's own credential can be pinned while the rest is
   minted. Nothing secret is written under `results/` or printed to the log.
   One more line goes into `.env` here: `MCP_GATEWAY_AUTH_TOKEN`, set to the same
   credential the tests send. Docker's MCP Gateway has one shared bearer token
   and no per-caller identity, so without this it generates its own at startup
   and refuses every pilot request.
7. It runs `./reproduce.sh` (harnesses), then `./reproduce.sh --pilot`, each
   under `timeout <run_timeout_minutes>m`. If `pilot_env_ssm_parameter` is set,
   the pilot identity tokens are pulled from SSM first and sourced; the minted
   set fills in only what that did not provide.
8. It runs `python3 -m runner validate` and `python3 -m runner scorecard`.
9. It writes `run-meta/manifest.json` (instance, host, versions, image digests,
   exit codes) and `run-meta/status.json` (phase reached, exit codes, the
   installed harness and its version, the IdP's status), uploads `results/`,
   `dist/`, the log and a tarball to S3, then calls `poweroff`.

Each result record's `run` block also carries `boot_seconds` (compose call to the
gateway answering, or to the readiness timeout) and
`readiness_timeout_seconds` (the window that profile was given). A boot that was
still going when the window closed is recorded as a number rather than inferred
from a not-run row.

`poweroff` plus `instance_initiated_shutdown_behavior = "terminate"` is the
termination. The instance never has `ec2:TerminateInstances`, so a bug in the
bootstrap cannot delete anything but itself.

## Cost of one full run

Region us-east-1, on-demand, Linux. Prices read from AWS's published price data
on **2026-12-20**:

| Item | Rate | Source | Quantity for one run | Cost |
|---|---|---|---|---|
| `m7i.large` instance (2 vCPU, 8 GiB) | $0.1008 / hour | [EC2 on-demand pricing](https://aws.amazon.com/ec2/pricing/on-demand/), machine feed `b0.p.awsstatic.com/pricing/2.0/meteredUnitMaps/ec2/USD/current/ec2-ondemand-without-sec-sel/US East (N. Virginia)/Linux/index.json` (published 2026-12-19) | 1.5 h | **$0.151** |
| EBS gp3 root, 40 GiB | $0.08 / GB-month | [EBS pricing](https://aws.amazon.com/ebs/pricing/), feed `.../meteredUnitMaps/ec2/USD/current/ebs.json` ("Storage General Purpose gp3 GB Mo") | 40 GiB x 1.5 h | **$0.007** |
| Public IPv4 (in use) | $0.005 / hour | [VPC pricing](https://aws.amazon.com/vpc/pricing/), feed `.../meteredUnitMaps/vpc/USD/current/vpc.json` | 1.5 h | **$0.008** |
| Data transfer out | $0.09 / GB after 100 GB/month free | [Data transfer pricing](https://aws.amazon.com/ec2/pricing/on-demand/#Data_Transfer), AWSDataTransfer price list (published 2026-12-16) | < 0.05 GB | **$0.00** |
| S3 storage (results, page, logs) | $0.023 / GB-month | [S3 pricing](https://aws.amazon.com/s3/pricing/) | < 10 MB | **~$0.00** |
| **Total, one 1.5-hour run** | | | | **$0.17** |

Same table at the other end of the range:

| Instance | $/hour | 1.5 h run | 2 h run |
|---|---|---|---|
| `t3.large` (2 vCPU, 8 GiB, burstable) | $0.0832 | $0.14 | $0.19 |
| `m7i.large` (2 vCPU, 8 GiB) **default** | $0.1008 | **$0.17** | $0.22 |
| `c7i.xlarge` (4 vCPU, 8 GiB) | $0.1785 | $0.28 | $0.38 |
| `m7i.xlarge` (4 vCPU, 16 GiB) | $0.2016 | $0.32 | $0.42 |

Notes on the numbers:

- EC2 bills per second with a 60-second minimum, so the totals scale with actual
  wall time rather than rounding up to whole hours.
- `t3` is cheaper per hour but burstable: a `docker pull` of four images plus a
  `docker build` is exactly the burst that drains CPU credits. If it throttles,
  the run gets longer and the saving shrinks. `m7i` has no credit model, which is
  why it is the default.
- Egress is effectively free at this size: the 100 GB/month free allowance is
  not close to being touched by a few MB of JSON and one HTML page.
- The source archive adds no line item: uploading to S3 is free, and the
  instance downloads it from the same region, which is free. It is a few hundred
  KB of storage at $0.023/GB-month.

### Expected runtime

| Phase | Estimate | Why |
|---|---|---|
| boot + apt + Docker install | 3-5 min | apt update, ~90 packages |
| clone + image pulls + `mock-mcp` build | 4-6 min | measured image sizes: `docker/mcp-gateway` 38.5 MB, `mcp-context-forge` 130 MB, `microsoft/mcp-gateway` 106 MB compressed, plus `agentgateway` and a Python base for the fixture |
| mcp-attest install (venv + wheel) | 20-40 s | one small pure-Python wheel from PyPI |
| test IdP build + mint + JWKS check | 10-20 s | `python:3.12-slim` base, no pip install, no compile |
| harness phase (4 gateways x 2 harnesses) | 10-20 min | readiness timeout is 180 s per gateway unless the profile declares its own (ContextForge: 420 s), harness timeout 900 s per harness; most of this is ContextForge's first start |
| pilot phase (12 tests x 4 gateways) | 10-25 min | most tests record `not-run` without identity tokens and finish fast; the ones that run dominate |
| validate + scorecard + upload | 1-2 min | |
| **Total** | **30-55 min** | budget 1.5 h, watchdog 3 h |

The worst case is bounded by `run_timeout_minutes` per phase (default 60) plus
install time, which is why the default TTL of 180 minutes sits above it.

## What can bill while idle

Everything below is either not created, or created and destroyed with the run.
The point of the list is that each one is a real way to keep paying:

| Thing | State in this setup | If it goes wrong |
|---|---|---|
| The instance | terminates itself at end of run or TTL | if cloud-init never runs, it bills at $0.1008/h until `terraform destroy` or `aws ec2 terminate-instances` |
| Root EBS volume | `delete_on_termination = true` | a stop instead of a terminate keeps it; `shutdown -h` here is a terminate by design |
| Elastic IP | none allocated | if you allocate one to reach the box and forget it, $0.005/h idle |
| NAT gateway | none created | ~$0.045/h if you add one for a private subnet |
| Load balancer | none | ~$0.0225/h |
| CloudWatch log group | none; the log goes to the console and S3 | a log group ingests and stores indefinitely |
| EBS snapshots / AMI | none created | a snapshot of 40 GiB is ~$2/month |
| S3 bucket | `force_destroy = true`, lifecycle expiry 30 days | keeping the bucket to keep results costs pennies per month, but it is not zero |
| Data transfer out | < 100 GB/month free tier | downloading multi-GB artifacts repeatedly at $0.09/GB |
| GitHub Actions (optional workflow) | destroys in an `if: always()` step | a cancelled job leaves the instance to its TTL watchdog, not to nothing |

## Getting results off without S3

The instance terminates itself when the run ends, so `scp` only works if you are
watching and grab the files before `poweroff`. That is why S3 is the default. If
you want the `scp` path anyway:

```hcl
# terraform.tfvars
key_name = "my-keypair"
ssh_cidr = "203.0.113.10/32"   # your address, /32, never 0.0.0.0/0
run_mode = "harnesses"
ttl_minutes = 240              # leave time to copy before it powers off
```

```bash
IP=$(terraform output -raw public_ip)
# while the run is going, in another terminal:
while ! ssh -i ~/.ssh/my-keypair.pem ubuntu@"$IP" 'test -d /opt/mcp-gateway-scorecard/results'; do sleep 20; done
scp -i ~/.ssh/my-keypair.pem -r ubuntu@"$IP":/opt/mcp-gateway-scorecard/results ./results
scp -i ~/.ssh/my-keypair.pem ubuntu@"$IP":/opt/mcp-gateway-scorecard/dist/index.html ./index.html
```

The instance user is `ubuntu` on Canonical's AMIs. The security group only opens
port 22 when both `key_name` and `ssh_cidr` are set; with the defaults there is
no inbound rule at all.

## Optional: GitHub Actions

`.github/workflows/aws-runner.yml` runs the same Terraform from a workflow
dispatch: apply, poll S3 for `run-meta/status.json`, download the artifacts,
then `terraform destroy` in a step guarded by `if: always()`. It assumes an IAM
role through GitHub OIDC, so no long-lived keys are stored in the repo.

It is off until you create that role and set a repository variable
`AWS_RUNNER_ROLE_ARN`. The trust policy should pin both the repo and the branch:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": { "Federated": "arn:aws:iam::<account>:oidc-provider/token.actions.githubusercontent.com" },
    "Action": "sts:AssumeRoleWithWebIdentity",
    "Condition": {
      "StringEquals": { "token.actions.githubusercontent.com:aud": "sts.amazonaws.com" },
      "StringLike": { "token.actions.githubusercontent.com:sub": "repo:<owner>/<repo>:ref:refs/heads/main" }
    }
  }]
}
```

The role needs the same permissions Terraform needs. If the workflow is
cancelled mid-run, the instance still terminates itself on its TTL; only the
bucket and its pennies survive, and the next run's destroy step does not know
about them, so clean those up by hand.

## What is not verified

- **No `terraform apply` has been run.** The configuration validates
  (`terraform validate`) but no instance has booted from it.
- **The bootstrap script has never executed on EC2.** It is `bash -n` clean and
  every step is logged, but "installs Docker on Ubuntu 24.04 and runs the suite"
  is a plan, not an observation.
- **The prices are a point-in-time read.** They come from AWS's published price
  data on 2026-12-20. AWS changes prices; re-read the pages before quoting these
  numbers to anyone.
- **The runtime is an estimate.** The suite has never run on a Docker host at
  all, so the 30-55 minute figure is derived from image sizes and configured
  timeouts, not from a stopwatch.
