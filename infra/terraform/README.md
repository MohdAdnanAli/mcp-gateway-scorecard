# Throwaway AWS runner

One instance, one run, then nothing. This is the "cloud VM instead of my laptop"
path: the box installs Docker and Python, clones the repo, runs `./reproduce.sh`,
pushes the results to S3 and terminates itself.

The cost estimate, the exact commands and the honest list of what can still bill
are in [`docs/AWS-RUNNER.md`](../../docs/AWS-RUNNER.md). Read that first; this
file only covers the Terraform itself.

## What gets created

| Resource | Why | Survives `destroy`? |
|---|---|---|
| `aws_instance.runner` (Ubuntu 24.04, gp3 root) | runs the suite | no, root volume is `delete_on_termination = true` |
| `aws_s3_bucket.results` | results, page, log, manifest, and the source archive | no, `force_destroy = true` |
| `aws_s3_object.repo_tarball` (tarball mode) | the repo archive the instance extracts | no, it lives in the bucket |
| `aws_iam_role` + instance profile | write to that one bucket prefix | no |
| `aws_security_group` | no inbound rules unless you ask for SSH | no |
| `random_id` | bucket and resource name suffix | n/a |

No VPC, NAT gateway, Elastic IP, load balancer, CloudWatch log group, or
snapshot is created. Those are the resources that keep billing after the thing
you cared about is gone.

## Usage

The repo does not have to exist on GitHub. By default Terraform uploads a local
archive to the run's bucket and the instance extracts it.

```bash
git archive --format=tar.gz -o ../scorecard-src.tar.gz HEAD   # from the repo root

cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
$EDITOR terraform.tfvars          # repo_tarball_path already points at ../../scorecard-src.tar.gz
terraform init
terraform plan                    # read it: one instance, one bucket, one tarball object
terraform apply
```

Then watch it without opening a port:

```bash
terraform output -raw follow_logs | bash     # user_data output, via the EC2 console
terraform output -raw results_url            # S3 console
terraform output -raw download_results | bash
```

Tear down (downloads first, then destroys, then proves nothing is left):

```bash
./scripts/destroy-and-verify.sh
```

## The three ways it stops

1. **The run ends.** `finish()` in `user_data.sh.tftpl` uploads everything and
   calls `poweroff`. `instance_initiated_shutdown_behavior = "terminate"` makes
   that a termination, so the root volume goes with it.
2. **The TTL fires.** The first thing the bootstrap does is
   `shutdown -h +<ttl_minutes>`. A wedged run, a hung `docker pull` or a runner
   that never returns still terminates itself.
3. **`terraform destroy`.** The manual guarantee, and the only one that also
   removes the bucket.

The one gap worth naming: if cloud-init never runs at all (no network, no route
to the metadata service), none of the instance-side timers exist. The instance
then bills at its hourly rate until you terminate it. `terraform destroy`, or
`aws ec2 terminate-instances --instance-ids <id>` from the output, is the
answer. Nothing here hides that.

## Variables worth knowing

- `source_mode` - `tarball` (default) or `git`.
- `repo_tarball_path` - the local archive, used in tarball mode. Uploaded to
  `<prefix>/source/repo.tar.gz`; the instance downloads, sha256s and extracts it.
  The archive may have a top-level directory or not; the bootstrap finds
  `reproduce.sh` either way.
- `repo_url` + `repo_ref` - used only in git mode. The clone is unauthenticated,
  so the repository must be public.
- `instance_type` - default `m7i.large`. `m7i.xlarge` doubles the vCPU and
  memory for exactly double the hourly price; see the cost table.
- `run_mode` - `harnesses`, `pilot`, or `both` (default). `both` runs
  `./reproduce.sh` and then `./reproduce.sh --pilot`.
- `run_timeout_minutes` - per phase. The runner's own timeouts are per gateway
  and per harness, so without this a single wedged gateway can eat the TTL.
- `ttl_minutes` - the watchdog.
- `allow_unverified_adapters` - sets `SCORECARD_ALLOW_UNVERIFIED_ADAPTERS`.
  Off, because both adapters are still unexecuted.
- `pilot_env_ssm_parameter` - an SSM `SecureString` holding a shell env file
  with `ALICE_TOKEN`, `BOB_TOKEN`, ... Never put those in `user_data`: it is
  readable from the instance metadata and the EC2 API.
- `key_name` + `ssh_cidr` - only for the documented `scp` fallback. Leave both
  empty and the security group has no inbound rules at all.

## Notes

- `terraform.tfvars` and `*.tfstate` are gitignored. State holds no secrets, but
  it does hold the bucket name and instance id.
- `user_data_replace_on_change = true`: editing the bootstrap replaces the
  instance rather than leaving a box running the old script.
- The instance reaches the internet through its auto-assigned public IPv4
  ($0.005/hour while it exists). It is not an Elastic IP, so nothing is left
  allocated after termination.
