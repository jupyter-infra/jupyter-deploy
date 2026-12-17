# S3 mounts (workspace_volumes_s3_owned, workspace_volumes_s3_external): S3 buckets that
# workspaces read as files, through Mountpoint for S3. Not POSIX file systems, and
# read-only: on the POSIX file systems each file carries its author's uid, but Mountpoint
# reaches S3 through one role for every workspace, so a write could not be traced back to
# a user. Data reaches the buckets out of band, under the writer's own IAM identity.
#
# The template creates the owned buckets and never modifies an external one. A namespace
# gets one claim per volume its cards mount; every namespace mounting a volume sees the
# same objects. Mountpoint shows every file as owned by the jd uid and the workspace's
# namespace group, readable by the group only: members read through the group, which
# private workspaces carry as a supplemental group and shared ones run as.
locals {
  # The bucket of each owned entry: its bucket_name, its bucket_prefix, or the
  # deployment's default bucket. Entries naming the same one share it.
  workspace_s3_owned_bucket_of = {
    for v in var.workspace_volumes_s3_owned : v["name"] => (
      contains(keys(v), "bucket_name") ? "name:${v["bucket_name"]}" :
      contains(keys(v), "bucket_prefix") ? "prefix:${v["bucket_prefix"]}" : "default"
    )
  }
  # bucket key => how Terraform names the bucket: an exact name, or a prefix it completes.
  workspace_s3_owned_buckets = {
    for key in distinct(values(local.workspace_s3_owned_bucket_of)) : key => {
      bucket        = startswith(key, "name:") ? trimprefix(key, "name:") : null
      bucket_prefix = startswith(key, "prefix:") ? trimprefix(key, "prefix:") : key == "default" ? local.bucket_name_prefixes["s3own"] : null
    }
  }

  # The JupyterDeployS3Bucket tag of each owned bucket: the deployment, then the bucket key.
  workspace_s3_owned_tags = [for key in keys(local.workspace_s3_owned_buckets) : "${random_id.postfix.hex}/${key}"]

  workspace_s3_external_by_name = { for v in var.workspace_volumes_s3_external : v["name"] => v }

  # claim => the volume, with the fields every volume type carries (workspace_storage.tf).
  # "bucket" sharing: neither per namespace nor per user, every namespace sees the same
  # objects; only the label the removal guards read.
  workspace_s3_claims = merge(
    {
      for v in var.workspace_volumes_s3_owned : "s3own-${v["name"]}" => {
        kind        = "s3own"
        claim       = "s3own-${v["name"]}"
        sharing     = "bucket"
        mount_point = lookup(v, "default_mount_point", v["name"])
      }
    },
    {
      for v in var.workspace_volumes_s3_external : "s3ext-${v["name"]}" => {
        kind        = "s3ext"
        claim       = "s3ext-${v["name"]}"
        sharing     = "bucket"
        mount_point = lookup(v, "default_mount_point", v["name"])
      }
    },
  )

  # claim => the bucket it mounts, the account that must own it, and the key prefix it
  # mounts it at ("" for the whole bucket). Bucket names are global: once a bucket is
  # deleted, any account may take its name, so every read checks the owner.
  workspace_s3_sources = merge(
    {
      for v in var.workspace_volumes_s3_owned : "s3own-${v["name"]}" => {
        bucket_name = aws_s3_bucket.workspace_owned[local.workspace_s3_owned_bucket_of[v["name"]]].id
        bucket_arn  = aws_s3_bucket.workspace_owned[local.workspace_s3_owned_bucket_of[v["name"]]].arn
        owner       = data.aws_caller_identity.current.account_id
        keys_prefix = lookup(v, "keys_prefix", "")
      }
    },
    {
      for v in var.workspace_volumes_s3_external : "s3ext-${v["name"]}" => {
        bucket_name = data.aws_s3_bucket.workspace_external[v["name"]].id
        bucket_arn  = data.aws_s3_bucket.workspace_external[v["name"]].arn
        owner       = data.external.workspace_external_owner[v["name"]].result.owner
        keys_prefix = lookup(v, "keys_prefix", "")
      }
    },
  )

  workspace_s3_external_kms_key_arns = distinct([
    for v in var.workspace_volumes_s3_external : v["kms_key_arn"] if contains(keys(v), "kms_key_arn")
  ])
}

# ── Owned buckets ─────────────────────────────────────────────────────────────
resource "aws_s3_bucket" "workspace_owned" {
  for_each = local.workspace_s3_owned_buckets

  bucket        = each.value.bucket
  bucket_prefix = each.value.bucket_prefix
  # `jd down` deletes the buckets and their objects; removing a bucket's last entry is
  # refused by workspace_shared_storage_termination_protection.
  force_destroy = true

  # The termination protection finds the deployment's buckets by this tag, which names
  # the deployment itself: custom_tags may override DeploymentId, not this.
  tags = merge(local.combined_tags, { JupyterDeployS3Bucket = "${random_id.postfix.hex}/${each.key}" })
}

# The aws/s3 managed key: same-account principals use it through S3 without a grant.
resource "aws_s3_bucket_server_side_encryption_configuration" "workspace_owned" {
  for_each = aws_s3_bucket.workspace_owned

  bucket = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "aws:kms"
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "workspace_owned" {
  for_each = aws_s3_bucket.workspace_owned

  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Requests without TLS are refused.
data "aws_iam_policy_document" "workspace_s3_owned_tls" {
  for_each = aws_s3_bucket.workspace_owned

  statement {
    sid       = "DenyInsecureTransport"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = [each.value.arn, "${each.value.arn}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "workspace_owned" {
  for_each = aws_s3_bucket.workspace_owned

  bucket = each.value.id
  policy = data.aws_iam_policy_document.workspace_s3_owned_tls[each.key].json

  depends_on = [aws_s3_bucket_public_access_block.workspace_owned]
}

# ── External buckets: read, never modified ────────────────────────────────────
data "aws_s3_bucket" "workspace_external" {
  for_each = local.workspace_s3_external_by_name

  bucket = each.value["bucket_name"]

  lifecycle {
    postcondition {
      condition     = self.bucket_region == var.region
      error_message = "workspace_volumes_s3_external ${each.key}: the bucket ${each.value["bucket_name"]} is in ${self.bucket_region}, not in the cluster's region ${var.region}."
    }
  }
}

# The owner, checked before anything is applied: a bucket name taken over by another
# account fails the plan. Mountpoint and the driver's policy check it again on every read.
data "external" "workspace_external_owner" {
  for_each = local.workspace_s3_external_by_name

  program = [
    "/bin/bash",
    "${path.module}/local-check-bucket-owner.sh",
    each.value["bucket_name"],
    lookup(each.value, "aws_account_owner", data.aws_caller_identity.current.account_id),
    var.region,
  ]
}

# ── The Mountpoint CSI driver's role ──────────────────────────────────────────
# Read-only on the declared buckets, each under its keys_prefix: list the keys, get the
# objects, and only while the bucket's owner is the expected account. No write action
# anywhere. One policy per volume, so that no policy outgrows
# IAM's size limit (8 volumes with long prefixes would); with the KMS one, at most 9 of
# the 10 policies a role may carry.
data "aws_iam_policy_document" "workspace_s3_mountpoint" {
  for_each = local.workspace_s3_sources

  statement {
    actions   = ["s3:ListBucket"]
    resources = [each.value.bucket_arn]
    dynamic "condition" {
      for_each = each.value.keys_prefix != "" ? [1] : []
      content {
        test     = "StringLike"
        variable = "s3:prefix"
        values   = ["${each.value.keys_prefix}*"]
      }
    }
    condition {
      test     = "StringEquals"
      variable = "s3:ResourceAccount"
      values   = [each.value.owner]
    }
  }

  statement {
    actions   = ["s3:GetObject"]
    resources = ["${each.value.bucket_arn}/${each.value.keys_prefix}*"]
    condition {
      test     = "StringEquals"
      variable = "s3:ResourceAccount"
      values   = [each.value.owner]
    }
  }
}

resource "aws_iam_policy" "workspace_s3_mountpoint" {
  for_each = local.workspace_s3_sources

  name   = "${local.resource_name_prefix}-s3-mountpoint-${each.key}"
  policy = data.aws_iam_policy_document.workspace_s3_mountpoint[each.key].json
  tags   = local.combined_tags
}

# The customer managed keys of external buckets: decrypt through S3 only.
data "aws_iam_policy_document" "workspace_s3_mountpoint_kms" {
  count = length(local.workspace_s3_external_kms_key_arns) > 0 ? 1 : 0

  statement {
    actions   = ["kms:Decrypt"]
    resources = local.workspace_s3_external_kms_key_arns
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["s3.${var.region}.amazonaws.com"]
    }
  }
}

resource "aws_iam_policy" "workspace_s3_mountpoint_kms" {
  count = length(local.workspace_s3_external_kms_key_arns) > 0 ? 1 : 0

  name   = "${local.resource_name_prefix}-s3-mountpoint-kms"
  policy = data.aws_iam_policy_document.workspace_s3_mountpoint_kms[0].json
  tags   = local.combined_tags
}

# Exists with or without mounts, so the driver never falls back to the node role; it
# reaches nothing while no volume is declared.
module "s3_mountpoint_role" {
  source             = "./modules/iam_role"
  role_name          = "${local.resource_name_prefix}-s3-mountpoint"
  assume_role_policy = data.aws_iam_policy_document.pod_identity_trust.json
  policy_arns        = aws_iam_policy.workspace_s3_mountpoint_kms[*].arn
  combined_tags      = local.combined_tags
}

# Keyed by volume, so removing one detaches its policy alone.
resource "aws_iam_role_policy_attachment" "workspace_s3_mountpoint" {
  for_each = aws_iam_policy.workspace_s3_mountpoint

  role       = module.s3_mountpoint_role.role_name
  policy_arn = each.value.arn
}

# ── PersistentVolume sources ──────────────────────────────────────────────────
# Read-only three times over: the source (csi.readOnly), Mountpoint (--read-only), and
# the workspace's volume mount (workspace_storage.tf). Every file shows as owned by the
# jd uid and the namespace group, read-only for the group, nothing for others.
# Mountpoint also sends the expected owner with every request, so a bucket another
# account owns fails the mount rather than serving its objects. The handle carries a
# digest of the bucket, its owner and the key prefix, so the guard refusing a moved
# source (workspace_storage.tf) refuses a change of any: a mount keeps its options while
# its pod lives, so a narrowed prefix would not narrow running workspaces.
locals {
  workspace_s3_pv_sources = merge([
    for ns, claims in local.workspace_ns_claims : {
      for c in claims : "${ns}/${c}" => {
        csi = {
          driver       = "s3.csi.aws.com"
          volumeHandle = "s3-${substr(sha256("${local.workspace_s3_sources[c].owner}:${local.workspace_s3_sources[c].bucket_name}/${local.workspace_s3_sources[c].keys_prefix}"), 0, 16)}.${c}.${ns}"
          readOnly     = true
          volumeAttributes = {
            bucketName           = local.workspace_s3_sources[c].bucket_name
            authenticationSource = "driver"
          }
        }
        mountOptions = concat(
          [
            "read-only",
            "region ${var.region}",
            "expected-bucket-owner ${local.workspace_s3_sources[c].owner}",
            "allow-other",
            # S3 objects have no owner or permissions of their own: Mountpoint shows every
            # file and directory with the owner, group and modes set here.
            # Owner: the deployment's own uid, which no workspace runs as, so no user gets
            # the owner's rights. One mount serves every member of the namespace, so it
            # cannot belong to any one of them.
            "uid=${local.workspace_jd_uid}",
            # Group: the namespace's gid. Private workspaces carry it as an extra group and
            # shared ones run as it, so every member of the namespace reads through it.
            "gid=${local.workspace_ns_gids[ns]}",
            # Files readable, directories listable, by the owner and the group only; nobody
            # writes, and other users see nothing.
            "file-mode=0440",
            "dir-mode=0550",
          ],
          local.workspace_s3_sources[c].keys_prefix != "" ? ["prefix ${local.workspace_s3_sources[c].keys_prefix}"] : [],
        )
      } if contains(keys(local.workspace_s3_claims), c)
    }
  ]...)
}

# ── Termination protection ────────────────────────────────────────────────────
# The plan holds no handle on a bucket no entry names any more: it finds the
# deployment's buckets by their tag (every deployment's, the tag value starting with
# this one's random postfix) and refuses when one is about to go.
data "aws_resourcegroupstaggingapi_resources" "workspace_s3_owned" {
  count = var.workspace_shared_storage_termination_protection == "enabled" ? 1 : 0

  resource_type_filters = ["s3"]
  tag_filter {
    key = "JupyterDeployS3Bucket"
  }

  lifecycle {
    postcondition {
      condition = length([
        for r in self.resource_tag_mapping_list : r
        if startswith(r.tags["JupyterDeployS3Bucket"], "${random_id.postfix.hex}/") && !contains(local.workspace_s3_owned_tags, r.tags["JupyterDeployS3Bucket"])
      ]) == 0
      error_message = "This change deletes buckets of workspace_volumes_s3_owned and every object in them, which workspace_shared_storage_termination_protection refuses: ${join(", ", [for r in self.resource_tag_mapping_list : r.resource_arn if startswith(r.tags["JupyterDeployS3Bucket"], "${random_id.postfix.hex}/") && !contains(local.workspace_s3_owned_tags, r.tags["JupyterDeployS3Bucket"])])}. Keep an entry naming each bucket, or set workspace_shared_storage_termination_protection to \"disabled\" for this change."
    }
  }
}
