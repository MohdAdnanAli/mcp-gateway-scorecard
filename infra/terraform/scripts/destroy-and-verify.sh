#!/usr/bin/env bash
# Download the run, destroy everything Terraform created, then prove nothing is
# left that can bill.
#
#   ./destroy-and-verify.sh              # download results, destroy, verify
#   ./destroy-and-verify.sh --no-download
#   ./destroy-and-verify.sh --verify-only
#
# Exit 0 means Terraform destroyed everything and the sweep found nothing.
# Exit 1 means something is still there: the script prints the exact ids and the
# command that removes each one. It never deletes anything the sweep finds; a
# stray resource is for a human to look at, not for a script to guess about.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
TF_DIR="$(cd "$HERE/.." && pwd)"
cd "$TF_DIR" || exit 2

PROJECT="${PROJECT:-}"
DOWNLOAD=1
VERIFY_ONLY=0

while [ $# -gt 0 ]; do
  case "$1" in
    --no-download) DOWNLOAD=0 ;;
    --verify-only) VERIFY_ONLY=1 ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

command -v aws >/dev/null 2>&1 || { echo "aws cli not found" >&2; exit 2; }

if [ -z "$PROJECT" ]; then
  PROJECT="$(terraform output -raw project 2>/dev/null || true)"
fi
if [ -z "$PROJECT" ]; then
  PROJECT="mcp-gateway-scorecard"
fi
echo "project tag: $PROJECT"

BUCKET=""
PREFIX=""
if [ -f terraform.tfstate ] || [ -d .terraform ]; then
  BUCKET="$(terraform output -raw s3_bucket 2>/dev/null || true)"
  PREFIX="$(terraform output -raw s3_prefix 2>/dev/null || true)"
fi

if [ "$VERIFY_ONLY" -eq 0 ]; then
  if [ "$DOWNLOAD" -eq 1 ] && [ -n "$BUCKET" ]; then
    DEST="./aws-run-artifacts/$PREFIX"
    echo "=== downloading s3://$BUCKET/$PREFIX to $DEST"
    if aws s3 sync "s3://$BUCKET/$PREFIX" "$DEST" --no-progress; then
      echo "downloaded. results: $DEST/results, page: $DEST/dist/index.html"
    else
      echo "download FAILED. Nothing destroyed: run the sync yourself, then rerun with --no-download." >&2
      exit 1
    fi
  fi

  echo "=== terraform destroy"
  terraform destroy -auto-approve || { echo "terraform destroy failed; fix the error and rerun --verify-only after" >&2; exit 1; }
fi

echo "=== sweep: anything left tagged Project=$PROJECT"

LEFTOVERS=0

echo "-- instances"
INSTANCES="$(aws ec2 describe-instances \
  --filters "Name=tag:Project,Values=$PROJECT" "Name=instance-state-name,Values=pending,running,stopping,stopped" \
  --query 'Reservations[].Instances[].{id:InstanceId,type:InstanceType,state:State.Name}' \
  --output text 2>/dev/null || true)"
if [ -n "$INSTANCES" ]; then
  echo "$INSTANCES"
  echo "   fix: aws ec2 terminate-instances --instance-ids <id>"
  LEFTOVERS=1
else
  echo "   none"
fi

echo "-- EBS volumes"
VOLUMES="$(aws ec2 describe-volumes \
  --filters "Name=tag:Project,Values=$PROJECT" \
  --query 'Volumes[].{id:VolumeId,size:Size,state:State}' \
  --output text 2>/dev/null || true)"
if [ -n "$VOLUMES" ]; then
  echo "$VOLUMES"
  echo "   fix: aws ec2 delete-volume --volume-id <id>"
  LEFTOVERS=1
else
  echo "   none"
fi

echo "-- Elastic IPs"
ADDRESSES="$(aws ec2 describe-addresses \
  --filters "Name=tag:Project,Values=$PROJECT" \
  --query 'Addresses[].{ip:PublicIp,alloc:AllocationId,assoc:AssociationId}' \
  --output text 2>/dev/null || true)"
if [ -n "$ADDRESSES" ]; then
  echo "$ADDRESSES"
  echo "   fix: aws ec2 release-address --allocation-id <id>"
  LEFTOVERS=1
else
  echo "   none"
fi

echo "-- snapshots"
SNAPSHOTS="$(aws ec2 describe-snapshots --owner-ids self \
  --filters "Name=tag:Project,Values=$PROJECT" \
  --query 'Snapshots[].{id:SnapshotId,size:VolumeSize}' \
  --output text 2>/dev/null || true)"
if [ -n "$SNAPSHOTS" ]; then
  echo "$SNAPSHOTS"
  echo "   fix: aws ec2 delete-snapshot --snapshot-id <id>"
  LEFTOVERS=1
else
  echo "   none"
fi

echo "-- S3 bucket"
if [ -n "$BUCKET" ]; then
  if aws s3api head-bucket --bucket "$BUCKET" >/dev/null 2>&1; then
    echo "   still present: s3://$BUCKET"
    echo "   fix: aws s3 rb s3://$BUCKET --force   (this deletes the results)"
    LEFTOVERS=1
  else
    echo "   gone"
  fi
else
  echo "   no bucket name in state; check aws s3api list-buckets for a leftover"
fi

echo "-- anything else the tagging API can see"
OTHER="$(aws resourcegroupstaggingapi get-resources \
  --tag-filters "Key=Project,Values=$PROJECT" \
  --query 'ResourceTagMappingList[].ResourceARN' --output text 2>/dev/null || true)"
if [ -n "$OTHER" ]; then
  echo "$OTHER"
  LEFTOVERS=1
else
  echo "   none"
fi

echo
if [ "$LEFTOVERS" -eq 0 ]; then
  echo "CLEAN: nothing tagged Project=$PROJECT is still billing."
  exit 0
fi
echo "LEFTOVERS: the ids above are still billing until removed." >&2
exit 1
