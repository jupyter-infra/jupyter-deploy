#!/bin/bash
# Finds at plan time the OpenAI models this account cannot call, so Codex's pick skips them: lists
# the <prefix>.openai.* inference profiles the patterns allow, and calls each once (16 tokens, in
# parallel). Quota is per account and region, so the identity running the plan stands in for the
# coding agents' role; a model without quota answers ThrottlingException, one the account cannot
# use AccessDeniedException.
# Usage: local-probe-codex-model.sh <region> <prefix> <patterns>
# <patterns> are comma-separated IAM wildcards on model IDs without the inference profile prefix.
#
# Prints the JSON the external data source reads: {"profiles", "unavailable", "detail"}, lists
# comma-separated. Fails the plan when the AWS CLI is missing or cannot list the profiles: a guess
# would replace the kept result (see the terraform_data reading it).
set -uo pipefail

region="$1"
prefix="$2"
IFS=, read -r -a patterns <<< "$3"

emit() {
  # The detail quotes AWS CLI errors: keep it one line of JSON-safe characters.
  local detail
  detail=$(printf '%s' "$3" | tr '\n"\\' '   ' | tr -s ' ')
  printf '{"profiles":"%s","unavailable":"%s","detail":"%s"}\n' "$1" "$2" "$detail"
  exit 0
}

if ! command -v aws >/dev/null 2>&1; then
  echo "The AWS CLI is not installed: it checks which OpenAI models this account can call." >&2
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
  emit "" "" "no ${prefix}.openai.* inference profile is allowed by the patterns"
fi

results=$(mktemp -d)
trap 'rm -rf "$results"' EXIT
for profile in "${profiles[@]}"; do
  (
    if ! answer=$(aws bedrock-runtime converse --region "$region" --model-id "$profile" \
        --messages '[{"role":"user","content":[{"text":"Reply OK"}]}]' \
        --inference-config maxTokens=16 --query stopReason --output text 2>&1); then
      printf '%s' "${answer#"${answer%%[![:space:]]*}"}" > "$results/$profile"
    fi
  ) &
done
wait

unavailable=()
detail=""
for profile in "${profiles[@]}"; do
  if [ -f "$results/$profile" ]; then
    unavailable+=("$profile")
    detail="${detail}${profile}: $(cat "$results/$profile"); "
  fi
done

all=$(IFS=,; printf '%s' "${profiles[*]}")
skipped=$(IFS=,; printf '%s' "${unavailable[*]:-}")
emit "$all" "$skipped" "$detail"
