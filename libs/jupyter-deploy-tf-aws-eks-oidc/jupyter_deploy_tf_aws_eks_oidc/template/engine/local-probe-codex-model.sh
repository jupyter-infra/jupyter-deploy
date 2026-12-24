#!/bin/bash
# Finds at plan time which OpenAI models this account can call, so Codex picks among them: lists
# the <prefix>.openai.* inference profiles the patterns allow, and calls each once (16 tokens, in
# parallel). Quota is per account and region, so the identity running the plan stands in for the
# coding agents' role; a model without quota answers ThrottlingException, one the account cannot
# use AccessDeniedException.
# A model not enabled in the account is never called: its first call would accept the provider's
# EULA on the admin's behalf. Enabling one stays the admin's step (see bedrock-integration.md).
# Usage: local-probe-codex-model.sh <region> <prefix> <patterns>
# <patterns> are comma-separated IAM wildcards on model IDs without the inference profile prefix.
#
# Prints the JSON the external data source reads: {"profiles", "available", "unavailable",
# "detail"}, lists comma-separated; available are the profiles that answered. Fails the plan when the AWS CLI is missing, too old to tell which models are
# enabled, or cannot list the profiles: a guess would replace the kept result (see the
# terraform_data reading it).
set -uo pipefail

region="$1"
prefix="$2"
IFS=, read -r -a patterns <<< "$3"

emit() {
  # The detail quotes AWS CLI errors: keep it one line of JSON-safe characters.
  local detail
  detail=$(printf '%s' "$4" | tr '\n"\\' '   ' | tr -s ' ')
  printf '{"profiles":"%s","available":"%s","unavailable":"%s","detail":"%s"}\n' "$1" "$2" "$3" "$detail"
  exit 0
}

if ! command -v aws >/dev/null 2>&1; then
  echo "The AWS CLI is not installed: it checks which OpenAI models this account can call." >&2
  exit 1
fi

# A CLI without the command answers "Invalid choice". Not `help`: it needs groff or mandoc, which
# many machines and containers lack.
cli_check=$(aws bedrock get-foundation-model-availability 2>&1)
if [[ "$cli_check" == *"Invalid choice"* ]]; then
  echo "The AWS CLI is too old to check which OpenAI models this account enabled: upgrade it to 2.27.42 or later." >&2
  exit 1
fi

if ! listed=$(aws bedrock list-inference-profiles --region "$region" --type-equals SYSTEM_DEFINED \
    --query "inferenceProfileSummaries[?starts_with(inferenceProfileId, '${prefix}.openai.')].inferenceProfileId" \
    --output text 2>&1); then
  echo "Listing the Bedrock inference profiles in ${region} failed: ${listed}" >&2
  exit 1
fi

profiles=()
for profile in $(printf '%s\n' $listed | sort); do
  for pattern in "${patterns[@]}"; do
    # Unquoted on the right: the pattern is a glob, as IAM reads it.
    if [[ "${profile#"$prefix".}" == $pattern ]]; then
      profiles+=("$profile")
      break
    fi
  done
done

if [ "${#profiles[@]}" -eq 0 ]; then
  emit "" "" "" "no ${prefix}.openai.* inference profile is allowed by the patterns"
fi

results=$(mktemp -d)
trap 'rm -rf "$results"' EXIT
for profile in "${profiles[@]}"; do
  (
    if ! enabled=$(aws bedrock get-foundation-model-availability --region "$region" \
        --model-id "${profile#"$prefix".}" \
        --query '[agreementAvailability.status, entitlementAvailability]' --output text 2>&1); then
      printf '%s' "${enabled#"${enabled%%[![:space:]]*}"}" > "$results/$profile"
      exit 0
    fi
    read -r agreement entitlement <<< "$enabled"
    if [ "$agreement" != AVAILABLE ] || [ "$entitlement" != AVAILABLE ]; then
      printf 'not enabled in this account (agreement %s, entitlement %s)' "$agreement" "$entitlement" > "$results/$profile"
      exit 0
    fi
    if ! answer=$(aws bedrock-runtime converse --region "$region" --model-id "$profile" \
        --messages '[{"role":"user","content":[{"text":"Reply OK"}]}]' \
        --inference-config maxTokens=16 --query stopReason --output text 2>&1); then
      printf '%s' "${answer#"${answer%%[![:space:]]*}"}" > "$results/$profile"
    fi
  ) &
done
wait

available=()
unavailable=()
detail=""
for profile in "${profiles[@]}"; do
  if [ ! -f "$results/$profile" ]; then
    available+=("$profile")
  else
    unavailable+=("$profile")
    detail="${detail}${profile}: $(cat "$results/$profile"); "
  fi
done

all=$(IFS=,; printf '%s' "${profiles[*]}")
answered=$(IFS=,; printf '%s' "${available[*]:-}")
skipped=$(IFS=,; printf '%s' "${unavailable[*]:-}")
emit "$all" "$answered" "$skipped" "$detail"
