# An encrypted EFS file system reachable over NFS from one security group, with a mount
# target per subnet. The file system policy admits the mount principals without root,
# the root principals as root, and TLS only.
resource "aws_efs_file_system" "this" {
  encrypted        = true
  performance_mode = "generalPurpose"
  throughput_mode  = "elastic"

  # Files untouched for 30 days move to Infrequent Access, and back on their next read.
  lifecycle_policy {
    transition_to_ia = "AFTER_30_DAYS"
  }
  lifecycle_policy {
    transition_to_primary_storage_class = "AFTER_1_ACCESS"
  }

  tags = merge(var.combined_tags, { Name = var.name })
}

# AWS Backup's daily automatic backups, kept 35 days in aws/efs/automatic-backup-vault,
# outlive the file system.
resource "aws_efs_backup_policy" "this" {
  file_system_id = aws_efs_file_system.this.id
  backup_policy {
    status = "ENABLED"
  }
}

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

resource "aws_efs_mount_target" "this" {
  count = var.subnet_count

  file_system_id  = aws_efs_file_system.this.id
  subnet_id       = var.subnet_ids[count.index]
  security_groups = [aws_security_group.this.id]

  # A file system without a policy admits any NFS client as root: no mount target
  # exists before the policy does.
  depends_on = [aws_efs_file_system_policy.this]
}

data "aws_iam_policy_document" "this" {
  statement {
    sid     = "MountWithoutRoot"
    actions = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite"]
    principals {
      type        = "AWS"
      identifiers = var.mount_principal_arns
    }
    resources = [aws_efs_file_system.this.arn]
    condition {
      test     = "Bool"
      variable = "elasticfilesystem:AccessedViaMountTarget"
      values   = ["true"]
    }
  }

  # Omitted when empty, as EFS refuses an empty principal list.
  dynamic "statement" {
    for_each = length(var.root_principal_arns) > 0 ? [1] : []
    content {
      sid     = "MountAsRoot"
      actions = ["elasticfilesystem:ClientMount", "elasticfilesystem:ClientWrite", "elasticfilesystem:ClientRootAccess"]
      principals {
        type        = "AWS"
        identifiers = var.root_principal_arns
      }
      resources = [aws_efs_file_system.this.arn]
      condition {
        test     = "Bool"
        variable = "elasticfilesystem:AccessedViaMountTarget"
        values   = ["true"]
      }
    }
  }

  statement {
    sid       = "TlsOnly"
    effect    = "Deny"
    actions   = ["*"]
    resources = [aws_efs_file_system.this.arn]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_efs_file_system_policy" "this" {
  file_system_id = aws_efs_file_system.this.id
  policy         = data.aws_iam_policy_document.this.json
}
