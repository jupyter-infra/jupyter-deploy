# S3 Files volumes (workspace_volumes_s3files): one Amazon S3 Files file system, on a
# bucket the template creates, holding every volume, with the layout of the EFS volumes
# (workspace_storage_efs.tf): /users.<volume>/<uid> and /ns.<volume>.<ns>/, each root
# created by its access point. S3 Files is NFS like EFS, mounted by the same CSI driver;
# the files are also objects of the bucket, which S3 Files keeps in sync.
# Workspaces never act as root on the file system: the file system policy grants mounts
# to the EFS CSI node role without ClientRootAccess, which only the cluster admins hold.
locals {
  workspace_s3files_enabled = length(var.workspace_volumes_s3files) > 0

  # volume name => its claim, sharing mode and default mount point.
  workspace_s3files_volumes = {
    for v in var.workspace_volumes_s3files : v["name"] => {
      kind        = "s3files"
      claim       = "s3files-${v["name"]}"
      sharing     = lookup(v, "sharing", "namespace")
      mount_point = lookup(v, "default_mount_point", v["name"])
    }
  }
  workspace_s3files_claims = { for name, v in local.workspace_s3files_volumes : v.claim => v }

  workspace_s3files_ns_shared = [
    for ns, claims in local.workspace_ns_claims : ns
    if anytrue([for c in claims : try(local.workspace_s3files_claims[c].sharing, "") == "namespace"])
  ]
  workspace_s3files_user_volume = try([for n, v in local.workspace_s3files_volumes : n if v.sharing == "user"][0], "")
  workspace_s3files_ns_volume   = try([for n, v in local.workspace_s3files_volumes : n if v.sharing == "namespace"][0], "")

  # The Name tag of the bucket, which the termination protection looks up.
  workspace_s3files_bucket_name_prefix = local.bucket_name_prefixes["s3files"]
}

module "workspace_s3files" {
  count  = local.workspace_s3files_enabled ? 1 : 0
  source = "./modules/s3files_file_system"

  name                       = "${local.resource_name_prefix}-s3files"
  bucket_name_prefix         = local.workspace_s3files_bucket_name_prefix
  noncurrent_version_days    = 30
  security_group_description = "NFS from the EKS cluster nodes to the workspace S3 Files file system"
  vpc_id                     = module.vpc.vpc_id
  subnet_ids                 = module.vpc.private_subnet_ids
  subnet_count               = module.vpc.private_subnet_count
  # Workspace pods share the node security group, so the policy is what keeps them out:
  # the CSI node role mounts without root, only the cluster admins (to remediate) as root.
  client_security_group_id = module.eks_cluster.cluster_security_group_id
  mount_principal_arns     = [module.efs_csi_node_role.role_arn]
  root_principal_arns      = local.workspace_efs_admin_arns
  combined_tags            = local.combined_tags
}

# ── Access points: the roots, created on the first mount ──────────────────────
resource "aws_s3files_access_point" "users" {
  count = local.workspace_s3files_user_volume != "" ? 1 : 0

  file_system_id = module.workspace_s3files[0].id
  root_directory {
    path = "/users.${local.workspace_s3files_user_volume}"
    creation_permissions {
      owner_uid = 0
      owner_gid = 0
      # 1777: everyone may create and list entries, and the sticky bit (leading 1) lets
      # only an entry's owner remove or rename it, as in /tmp. The card's init container,
      # the only one mounting this root, creates the owner's /users.<volume>/<uid> (0700).
      # The kubelet mounts that entry alone into the workspace (subPath), and first opens
      # this root for reading. The file-system policy grants root access to admins only,
      # so the kubelet, root on the node, is nobody (65534) to the file system: the root
      # must be readable by others.
      permissions = "1777"
    }
  }
  tags = merge(local.combined_tags, { Name = "${local.resource_name_prefix}-s3files-users" })
}

resource "aws_s3files_access_point" "namespaces" {
  for_each = toset(local.workspace_s3files_ns_shared)

  file_system_id = module.workspace_s3files[0].id
  root_directory {
    path = "/ns.${local.workspace_s3files_ns_volume}.${each.key}"
    creation_permissions {
      owner_uid = 0
      owner_gid = tonumber(local.workspace_ns_gids[each.key])
      # Owned by root, which no workspace runs as, so no member owns the root and none can
      # chmod, chown or remove it. Setgid (2): what members create inherits the namespace
      # gid, so the rest of the namespace can reach it. rwx for owner and group (7, 7),
      # nothing for others (0): only the namespace's members get in.
      permissions = "2770"
    }
  }
  tags = merge(local.combined_tags, { Name = "${local.resource_name_prefix}-s3files-ns-${each.key}" })
}

# ── PersistentVolume sources ──────────────────────────────────────────────────
locals {
  workspace_s3files_pv_sources = merge([
    for ns, claims in local.workspace_ns_claims : {
      for c in claims : "${ns}/${c}" => {
        csi = {
          driver       = "efs.csi.aws.com"
          volumeHandle = "s3files:${module.workspace_s3files[0].id}::${local.workspace_s3files_claims[c].sharing == "user" ? one(aws_s3files_access_point.users[*].id) : aws_s3files_access_point.namespaces[ns].id}"
        }
        # S3 Files always mounts with TLS and IAM.
        mountOptions = []
      } if contains(keys(local.workspace_s3files_claims), c)
    }
  ]...)
}

# ── Termination protection ────────────────────────────────────────────────────
# With no volume left, the plan holds no handle on the bucket, so it finds a live one by
# its Name tag (unique: the prefix carries the cluster's random postfix) and refuses.
data "aws_resourcegroupstaggingapi_resources" "workspace_s3files" {
  count = !local.workspace_s3files_enabled && var.workspace_shared_storage_termination_protection == "enabled" ? 1 : 0

  resource_type_filters = ["s3"]
  tag_filter {
    key    = "Name"
    values = [local.workspace_s3files_bucket_name_prefix]
  }

  lifecycle {
    postcondition {
      condition     = length(self.resource_tag_mapping_list) == 0
      error_message = "Removing the last workspace_volumes_s3files volume deletes the S3 Files file system and its bucket ${try(self.resource_tag_mapping_list[0].resource_arn, "")} with every file in it, which workspace_shared_storage_termination_protection refuses. Keep a volume, or set workspace_shared_storage_termination_protection to \"disabled\" for this change."
    }
  }
}
