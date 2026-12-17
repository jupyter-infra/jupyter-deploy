#!/bin/bash
# Checks at plan time that an external bucket belongs to the account it is declared with
# (workspace_storage_s3.tf). Usage: local-check-bucket-owner.sh <bucket> <account-id> <region>
#
# S3 answers 403 when the owner differs, the same answer as for a bucket this identity
# cannot read, so the message names both. Prints the JSON the external data source reads.
set -euo pipefail

bucket="$1"
owner="$2"
region="$3"

if ! error=$(aws s3api head-bucket --bucket "$bucket" --expected-bucket-owner "$owner" --region "$region" 2>&1 >/dev/null); then
  error="${error#"${error%%[![:space:]]*}"}"
  echo "The bucket ${bucket} is not owned by the account ${owner}, or the identity running this plan cannot read it: ${error}" >&2
  exit 1
fi

printf '{"owner":"%s"}\n' "$owner"
