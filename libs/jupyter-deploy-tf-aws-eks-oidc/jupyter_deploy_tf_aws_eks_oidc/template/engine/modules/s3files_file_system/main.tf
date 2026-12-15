# An Amazon S3 Files file system on a bucket of its own, reachable over NFS from one
# security group, with a mount target per subnet. S3 Files keeps the files and the
# bucket's objects in sync through a role it assumes. The file system policy admits the
# mount principals without root, the root principals as root, and the mount targets only.
data "aws_partition" "current" {}
data "aws_region" "current" {}
data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  region     = data.aws_region.current.region
  partition  = data.aws_partition.current.partition
}

# Versioned (S3 Files requires it), KMS-encrypted, private; `jd down` empties and deletes it.
module "bucket" {
  source = "../s3_bucket"

  bucket_name_prefix = var.bucket_name_prefix
  combined_tags      = var.combined_tags
}

# Every sync of a modified file is a new version: expire the noncurrent ones after
# noncurrent_version_days, also the in-bucket recovery window of an overwritten or
# deleted file, then the delete markers left with no version behind them.
resource "aws_s3_bucket_lifecycle_configuration" "this" {
  bucket = module.bucket.bucket_name

  rule {
    id     = "s3files-versions"
    status = "Enabled"
    filter {}

    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_version_days
    }
    expiration {
      expired_object_delete_marker = true
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  depends_on = [module.bucket]
}

# ── The role S3 Files assumes to sync the file system with the bucket ──────────
data "aws_iam_policy_document" "sync_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["elasticfilesystem.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
    condition {
      test     = "ArnLike"
      variable = "aws:SourceArn"
      values   = ["arn:${local.partition}:s3files:${local.region}:${local.account_id}:file-system/*"]
    }
  }
}

data "aws_iam_policy_document" "sync" {
  statement {
    sid       = "S3BucketPermissions"
    actions   = ["s3:ListBucket", "s3:ListBucketVersions"]
    resources = [module.bucket.bucket_arn]
  }
  statement {
    sid       = "S3ObjectPermissions"
    actions   = ["s3:AbortMultipartUpload", "s3:DeleteObject*", "s3:GetObject*", "s3:List*", "s3:PutObject*"]
    resources = ["${module.bucket.bucket_arn}/*"]
  }
  # The bucket's KMS key, through S3 and for this bucket only.
  statement {
    sid       = "UseKmsKeyWithS3Files"
    actions   = ["kms:GenerateDataKey", "kms:Encrypt", "kms:Decrypt", "kms:ReEncryptFrom", "kms:ReEncryptTo"]
    resources = ["arn:${local.partition}:kms:${local.region}:${local.account_id}:*"]
    condition {
      test     = "StringLike"
      variable = "kms:ViaService"
      values   = ["s3.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "kms:EncryptionContext:aws:s3:arn"
      values   = [module.bucket.bucket_arn, "${module.bucket.bucket_arn}/*"]
    }
  }
  # The EventBridge rules through which S3 Files hears of bucket changes.
  statement {
    sid       = "EventBridgeManage"
    actions   = ["events:DeleteRule", "events:DisableRule", "events:EnableRule", "events:PutRule", "events:PutTargets", "events:RemoveTargets"]
    resources = ["arn:${local.partition}:events:*:*:rule/DO-NOT-DELETE-S3-Files*"]
    condition {
      test     = "StringEquals"
      variable = "events:ManagedBy"
      values   = ["elasticfilesystem.amazonaws.com"]
    }
  }
  statement {
    sid       = "EventBridgeRead"
    actions   = ["events:DescribeRule", "events:ListRuleNamesByTarget", "events:ListRules", "events:ListTargetsByRule"]
    resources = ["arn:${local.partition}:events:*:*:rule/*"]
  }
}

resource "aws_iam_role" "sync" {
  name               = "${var.name}-sync"
  assume_role_policy = data.aws_iam_policy_document.sync_trust.json
  tags               = var.combined_tags
}

resource "aws_iam_role_policy" "sync" {
  name   = "s3files-sync"
  role   = aws_iam_role.sync.id
  policy = data.aws_iam_policy_document.sync.json
}

# ── File system and its policy ────────────────────────────────────────────────
resource "aws_s3files_file_system" "this" {
  bucket   = module.bucket.bucket_arn
  role_arn = aws_iam_role.sync.arn
  tags     = merge(var.combined_tags, { Name = var.name })

  # S3 Files reads the role's permissions when it creates the file system, and requires the
  # bucket's versioning and encryption, which the bucket module's outputs do not wait for.
  depends_on = [aws_iam_role_policy.sync, module.bucket]
}

data "aws_iam_policy_document" "this" {
  statement {
    sid     = "MountWithoutRoot"
    actions = ["s3files:ClientMount", "s3files:ClientWrite"]
    principals {
      type        = "AWS"
      identifiers = var.mount_principal_arns
    }
    resources = [aws_s3files_file_system.this.arn]
    condition {
      test     = "Bool"
      variable = "s3files:AccessedViaMountTarget"
      values   = ["true"]
    }
  }

  # Omitted when empty, as a policy refuses an empty principal list.
  dynamic "statement" {
    for_each = length(var.root_principal_arns) > 0 ? [1] : []
    content {
      sid     = "MountAsRoot"
      actions = ["s3files:ClientMount", "s3files:ClientWrite", "s3files:ClientRootAccess"]
      principals {
        type        = "AWS"
        identifiers = var.root_principal_arns
      }
      resources = [aws_s3files_file_system.this.arn]
      condition {
        test     = "Bool"
        variable = "s3files:AccessedViaMountTarget"
        values   = ["true"]
      }
    }
  }

  # Clients connect through the mount targets only, never the regional endpoints.
  statement {
    sid       = "MountTargetsOnly"
    effect    = "Deny"
    actions   = ["s3files-endpoint:*"]
    resources = [aws_s3files_file_system.this.arn]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
  }
}

resource "aws_s3files_file_system_policy" "this" {
  file_system_id = aws_s3files_file_system.this.id
  policy         = data.aws_iam_policy_document.this.json
}

# ── Network ───────────────────────────────────────────────────────────────────
# NFS from the client security group only; the file system policy then refuses a
# mount without a mount principal's credentials.
resource "aws_security_group" "this" {
  name_prefix = "${var.name}-"
  description = var.security_group_description
  vpc_id      = var.vpc_id
  tags        = merge(var.combined_tags, { Name = var.name })

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "nfs" {
  security_group_id            = aws_security_group.this.id
  description                  = "NFS from the client security group"
  ip_protocol                  = "tcp"
  from_port                    = 2049
  to_port                      = 2049
  referenced_security_group_id = var.client_security_group_id
  tags                         = var.combined_tags
}

resource "aws_s3files_mount_target" "this" {
  count = var.subnet_count

  file_system_id  = aws_s3files_file_system.this.id
  subnet_id       = var.subnet_ids[count.index]
  security_groups = [aws_security_group.this.id]

  # No mount target exists before the policy that refuses root to the mount principals.
  depends_on = [aws_s3files_file_system_policy.this]
}
