# Bedrock access for the coding agents (Claude Code, Codex) in the jupyter image.
# Both call bedrock-runtime in the deployment region through cross-region inference
# profiles, so one IAM policy covers both. The policy sits on a dedicated role the
# instance role may assume: the jupyter container never holds the instance role, only
# this Bedrock-only one, so a prompt-injected agent cannot reach the host's AWS grants.
# Every user of the app shares that role: Bedrock usage is not attributable per user.
locals {
  # Claude models are offered in Asia-Pacific only on the jp., au. and global. profiles
  # (no "apac."), and ca-central-1 uses the us. profiles, so those regions are listed
  # explicitly. Other ap-* regions get no geo prefix and fall back to the global
  # profiles with a plan-time warning (check "bedrock_geo_fallback").
  bedrock_region_prefixes = {
    "ap-northeast-1" = "jp"
    "ap-northeast-3" = "jp"
    "ap-southeast-2" = "au"
    "ca-central-1"   = "us"
  }

  # The cross-region inference profile prefix of the deployment region's geography,
  # as Claude Code derives it from AWS_REGION. Pinned on both clients
  # (ANTHROPIC_BEDROCK_REGION_PREFIX, the Codex model) so they and the IAM grants
  # cannot diverge.
  # Empty outside the commercial and GovCloud partitions: the isolated ones (e.g.
  # us-iso-*) have no cross-region inference profiles.
  bedrock_geo_prefix = (
    data.aws_partition.current.partition == "aws-us-gov" ? "us-gov" :
    data.aws_partition.current.partition != "aws" ? "" :
    lookup(local.bedrock_region_prefixes, var.region, startswith(var.region, "us-") ? "us" : startswith(var.region, "eu-") ? "eu" : "")
  )
  bedrock_profile_prefix = (
    var.bedrock_inference_scope == "global" ? "global" :
    local.bedrock_geo_prefix != "" ? local.bedrock_geo_prefix :
    data.aws_partition.current.partition == "aws" ? "global" : ""
  )

  # Codex only reaches OpenAI models, which a pattern must allow. A literal prefix
  # check: patterns like "op*" are not worth a glob engine.
  bedrock_codex_allowed = anytrue([
    for p in var.bedrock_model_patterns : startswith(p, "openai") || startswith(p, "*")
  ])

  bedrock_profile_arns = [
    for p in var.bedrock_model_patterns :
    "arn:${data.aws_partition.current.partition}:bedrock:${var.region}:${data.aws_caller_identity.current.account_id}:inference-profile/${local.bedrock_profile_prefix}.${p}"
  ]

  # Global profiles route to the region-less foundation model ARN.
  bedrock_foundation_model_arns = flatten([
    for p in var.bedrock_model_patterns : [
      "arn:${data.aws_partition.current.partition}:bedrock:*::foundation-model/${p}",
      "arn:${data.aws_partition.current.partition}:bedrock:::foundation-model/${p}",
    ]
  ])
}

data "aws_iam_policy_document" "bedrock_inference" {
  # Claude Code and Codex call the inference profile in the deployment region...
  statement {
    sid       = "InvokeInferenceProfile"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = local.bedrock_profile_arns
  }

  # Codex's OpenAI-compatible calls are also authorized against the account's
  # default Bedrock project; the model is still gated by the profile grant above.
  statement {
    sid       = "InvokeDefaultProject"
    actions   = ["bedrock:InvokeModel"]
    resources = ["arn:${data.aws_partition.current.partition}:bedrock:${var.region}:${data.aws_caller_identity.current.account_id}:project/default"]
  }

  # ...which routes to the foundation model in any region of its scope; allowed
  # only through that profile, never as a direct call.
  statement {
    sid       = "InvokeFoundationModelViaProfile"
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = local.bedrock_foundation_model_arns
    condition {
      test     = "StringLike"
      variable = "bedrock:InferenceProfileArn"
      values   = local.bedrock_profile_arns
    }
  }

  # Model discovery (Claude Code's /model). The List actions take no resource, so
  # they need "*"; reads are limited to the granted profiles and models.
  statement {
    sid       = "ListModels"
    actions   = ["bedrock:ListFoundationModels", "bedrock:ListInferenceProfiles"]
    resources = ["*"]
  }

  statement {
    sid       = "GetGrantedModels"
    actions   = ["bedrock:GetFoundationModel", "bedrock:GetInferenceProfile"]
    resources = concat(local.bedrock_profile_arns, local.bedrock_foundation_model_arns)
  }
}

resource "aws_iam_policy" "bedrock_inference" {
  count       = var.bedrock_enabled ? 1 : 0
  name_prefix = "bedrock-inference-"
  tags        = local.combined_tags
  policy      = data.aws_iam_policy_document.bedrock_inference.json
}

data "aws_iam_policy_document" "bedrock_app_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [module.ec2_iam_role.execution_role_arn]
    }
  }
}

resource "aws_iam_role" "bedrock_app" {
  count                 = var.bedrock_enabled ? 1 : 0
  name_prefix           = "bedrock-app-"
  description           = "Bedrock inference for the coding agents in the jupyter container; assumed by the instance role."
  assume_role_policy    = data.aws_iam_policy_document.bedrock_app_trust.json
  max_session_duration  = 3600
  force_detach_policies = true
  tags                  = local.combined_tags

  lifecycle {
    precondition {
      condition     = local.bedrock_profile_prefix != ""
      error_message = "${var.region} (${data.aws_partition.current.partition}) has no Bedrock cross-region inference profiles: disable bedrock_enabled."
    }
    precondition {
      # Global profiles route to commercial regions only.
      condition     = var.bedrock_inference_scope != "global" || data.aws_partition.current.partition == "aws"
      error_message = "bedrock_inference_scope \"global\" is only available in the commercial AWS partition, not ${data.aws_partition.current.partition}: use \"geo\"."
    }
  }
}

resource "aws_iam_role_policy_attachment" "bedrock_inference" {
  count      = var.bedrock_enabled ? 1 : 0
  role       = aws_iam_role.bedrock_app[0].name
  policy_arn = aws_iam_policy.bedrock_inference[0].arn
}

data "aws_iam_policy_document" "assume_bedrock_app" {
  count = var.bedrock_enabled ? 1 : 0
  statement {
    actions   = ["sts:AssumeRole"]
    resources = [aws_iam_role.bedrock_app[0].arn]
  }
}

resource "aws_iam_policy" "assume_bedrock_app" {
  count       = var.bedrock_enabled ? 1 : 0
  name_prefix = "assume-bedrock-app-"
  tags        = local.combined_tags
  policy      = data.aws_iam_policy_document.assume_bedrock_app[0].json
}

resource "aws_iam_role_policy_attachment" "assume_bedrock_app" {
  count      = var.bedrock_enabled ? 1 : 0
  role       = module.ec2_iam_role.execution_role_name
  policy_arn = aws_iam_policy.assume_bedrock_app[0].arn
}

check "bedrock_geo_fallback" {
  assert {
    condition     = !var.bedrock_enabled || var.bedrock_inference_scope == "global" || local.bedrock_geo_prefix != ""
    error_message = "${var.region} has no geographic Bedrock inference profiles, so the coding agents use the global ones. Set bedrock_inference_scope to \"global\" to make that explicit."
  }
}

# Bedrock offers the OpenAI models through US and global inference profiles only.
check "bedrock_codex_profile" {
  assert {
    condition     = !var.bedrock_enabled || !local.bedrock_codex_allowed || contains(["us", "global"], local.bedrock_profile_prefix)
    error_message = "Bedrock has no ${local.bedrock_profile_prefix}.openai.* inference profiles, so Codex cannot reach its model from ${var.region}; outside GovCloud, set bedrock_inference_scope to \"global\" to use Codex. Claude Code is unaffected."
  }
}

# ── Codex's model ─────────────────────────────────────────────────────────────
# Codex pins the model its release ranks best, and an account may lack quota for it (AWS can
# default a new model's quota to 0). The plan calls every allowed OpenAI inference profile once,
# as the identity running it, and the image build picks among the ones that answered.
locals {
  codex_model_probed = (
    var.bedrock_enabled && var.bedrock_codex_model_probe_enabled && local.bedrock_codex_allowed
    && contains(["us", "global"], local.bedrock_profile_prefix)
  )
}

data "external" "codex_model_probe" {
  count = local.codex_model_probed ? 1 : 0

  program = [
    "/bin/bash",
    "${path.module}/local-probe-codex-model.sh",
    var.region,
    local.bedrock_profile_prefix,
    join(",", var.bedrock_model_patterns),
  ]
}

# The probe runs on every plan, but only its first result is kept, so a passing throttle never
# swaps the model (and rebuilds the image). Terraform stores the triggers below in the state and
# compares them on each plan; any difference replaces this resource, which takes the probe's
# current result:
# - region, prefix, patterns or codex_version: the deployer changed what Codex may use.
# - the listed profiles: Bedrock added or retired a model. A retired model's profile drops out of
#   the listing, so the new result no longer has it, and the pick only takes models that answered.
# - no model answered: a first probe where nothing answered (no quota or no model enabled yet)
#   is taken again as soon as one does, rather than kept.
resource "terraform_data" "codex_available_models" {
  count = local.codex_model_probed ? 1 : 0

  input = data.external.codex_model_probe[0].result["available"]
  triggers_replace = [
    var.region,
    local.bedrock_profile_prefix,
    var.bedrock_model_patterns,
    var.codex_version,
    data.external.codex_model_probe[0].result["profiles"],
    data.external.codex_model_probe[0].result["available"] == "",
  ]

  # Plans keep the stored input over a new probe result; a replacement (first create or a
  # changed trigger) takes the new one. Read through input: the output is unknown until apply.
  lifecycle {
    ignore_changes = [input]
  }
}

check "codex_model_probe" {
  assert {
    condition = alltrue([
      for probe in data.external.codex_model_probe :
      probe.result["profiles"] == "" || probe.result["available"] != ""
    ])
    error_message = "Codex may not reach its model: none of the OpenAI models allowed is enabled in this account with quota left (${join("", [for probe in data.external.codex_model_probe : probe.result["detail"]])}). Enable one or request quota for it (see the Bedrock integration docs); the next `jd config` probes again, then run `jd up`."
  }
}
