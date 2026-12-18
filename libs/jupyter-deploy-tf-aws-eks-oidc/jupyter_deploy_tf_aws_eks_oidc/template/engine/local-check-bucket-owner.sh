#!/bin/bash
# Checks at plan time that an external bucket belongs to the account it is declared with,
# and sits in the cluster's region (workspace_storage_s3.tf).
# Usage: local-check-bucket-owner.sh <bucket> <account-id> <region>
#
# S3 answers 403 when the owner differs, the same answer as for a bucket this identity
# cannot read, so the message names both. Prints the JSON the external data source reads.
set -euo pipefail

bucket="$1"
owner="$2"
region="$3"

if ! answer=$(aws s3api head-bucket --bucket "$bucket" --expected-bucket-owner "$owner" --region "$region" --query BucketRegion --output text 2>&1); then
  answer="${answer#"${answer%%[![:space:]]*}"}"
  echo "The bucket ${bucket} is not owned by the account ${owner}, or the identity running this plan cannot read it: ${answer}" >&2
  exit 1
fi

if [ "$answer" != "$region" ]; then
  echo "The bucket ${bucket} is in ${answer}, not in the cluster's region ${region}." >&2
  exit 1
fi

printf '{"bucket":"%s","owner":"%s"}\n' "$bucket" "$owner"
