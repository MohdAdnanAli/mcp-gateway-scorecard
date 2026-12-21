output "project" {
  description = "Tag value every resource carries, and what the destroy sweep searches for."
  value       = var.project
}

output "source_mode" {
  description = "Where the instance got the repo: tarball (uploaded to S3 by this config) or git."
  value       = var.source_mode
}

output "source_location" {
  description = "What was actually handed to the instance."
  value       = var.source_mode == "tarball" ? "s3://${aws_s3_bucket.results.bucket}/${local.repo_tarball_s3}" : "${var.repo_url}#${var.repo_ref}"
}

output "instance_id" {
  description = "The one instance. It terminates itself when the run ends or the TTL fires."
  value       = aws_instance.runner.id
}

output "public_ip" {
  description = "Public address, for the optional scp fallback."
  value       = aws_instance.runner.public_ip
}

output "s3_bucket" {
  description = "Bucket the run uploads to."
  value       = aws_s3_bucket.results.bucket
}

output "s3_prefix" {
  description = "Key prefix for this run. Artifacts land under <prefix>/results, /dist, /logs, /run-meta."
  value       = local.prefix
}

output "results_url" {
  description = "Console URL for the uploaded results."
  value       = "https://s3.console.aws.amazon.com/s3/buckets/${aws_s3_bucket.results.bucket}?prefix=${local.prefix}/"
}

output "follow_logs" {
  description = "Watch the run without opening a port: the instance streams user_data output to its console log."
  value       = "aws ec2 get-console-output --instance-id ${aws_instance.runner.id} --output text --query Output"
}

output "shell" {
  description = "Best-effort interactive shell with no inbound rule (needs the SSM agent to have come up)."
  value       = var.enable_ssm ? "aws ssm start-session --target ${aws_instance.runner.id}" : "SSM disabled; use the console log or the scp fallback"
}

output "download_results" {
  description = "Pull the run back to the machine that ran Terraform."
  value       = "aws s3 sync s3://${aws_s3_bucket.results.bucket}/${local.prefix} ./aws-run-artifacts/${local.prefix}"
}

output "destroy" {
  description = "The teardown. Download first: force_destroy deletes the bucket and its objects."
  value       = "infra/terraform/scripts/destroy-and-verify.sh"
}
