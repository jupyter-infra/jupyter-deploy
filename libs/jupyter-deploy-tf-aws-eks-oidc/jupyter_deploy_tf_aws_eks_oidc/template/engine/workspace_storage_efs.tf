# EFS volumes (workspace_volumes_efs): one EFS file system holding every volume, with
# a directory per user or per namespace. The workspace-defaults chart binds one claim
# per {namespace x volume} its cards mount to the volume's access point, and the cards
# mount the claims (workspaces.tf).
#
# File layout and who reaches what, one directory per volume (and namespace) at the file
# system root, so that a volume declared later, or under another name, never sees the files
# of a removed one. The roots sit at the top on purpose: EFS creates an access point root's
# missing parents with that access point's owner and mode, so a setgid parent created for
# one namespace would hand its group to every other namespace's root.
#   /users.<volume>/<uid>      sharing = "user": mode 0700, owned by the user, mounted at
#                              ~/<mount point> (subPath <uid>). The card's init container
#                              alone mounts /users.<volume> (mode 1777, sticky): it creates
#                              the owner's directory but removes no one else's.
#   /ns.<volume>.<ns>/         sharing = "namespace": mode 2770, root:<namespace gid>,
#                              mounted at ~/<mount point>; every workspace of the namespace
#                              reads and writes, and new files keep the namespace group.
#                              Neither part holds a dot, so no two roots share a path, and
#                              the longest (a 32-character volume, a 63-character
#                              namespace) fits the 100-character access point limit.
# Removing a volume keeps its directory and files on the file system (an admin deletes
# them); removing the last volume deletes the file system and every file on it, which
# workspace_shared_storage_termination_protection refuses.
# Workspaces never act as root on the file system: the file system policy grants
# mounts to the EFS CSI node role only, without ClientRootAccess, which only the
# cluster admins hold (to remediate from outside the cluster).
locals {
  workspace_efs_enabled = length(var.workspace_volumes_efs) > 0

  # volume name => its claim, sharing mode and default mount point.
  workspace_efs_volumes = {
    for v in var.workspace_volumes_efs : v["name"] => {
      kind        = "efs"
      claim       = "efs-${v["name"]}"
      sharing     = lookup(v, "sharing", "namespace")
      mount_point = lookup(v, "default_mount_point", v["name"])
    }
  }
  workspace_efs_claims = { for name, v in local.workspace_efs_volumes : v.claim => v }

  # Namespaces whose cards mount the namespace volume, each with its own access point.
  workspace_efs_ns_shared = [
    for ns, claims in local.workspace_ns_claims : ns
    if anytrue([for c in claims : try(local.workspace_efs_claims[c].sharing, "") == "namespace"])
  ]
  workspace_efs_has_user_volume = anytrue([for v in values(local.workspace_efs_volumes) : v.sharing == "user"])
  # The volume of each mode (at most one each, a variable validation), or "".
  workspace_efs_user_volume = try([for n, v in local.workspace_efs_volumes : n if v.sharing == "user"][0], "")
  workspace_efs_ns_volume   = try([for n, v in local.workspace_efs_volumes : n if v.sharing == "namespace"][0], "")
}

locals {
  # The cluster admins (admin_role_names, admin_user_names and the caller), who alone
  # may act as root on the file system.
  workspace_efs_admin_arns = concat(
    [for r in data.aws_iam_role.admin : r.arn],
    [for u in data.aws_iam_user.admin : u.arn],
  )
}

module "workspace_efs" {
  count  = local.workspace_efs_enabled ? 1 : 0
  source = "./modules/efs_file_system"

  name                       = "${local.resource_name_prefix}-efs"
  security_group_description = "NFS from the EKS cluster nodes to the workspace EFS file system"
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

# EFS creates each root directory, with this owner and mode, on the first mount.
resource "aws_efs_access_point" "users" {
  count = local.workspace_efs_has_user_volume ? 1 : 0

  file_system_id = module.workspace_efs[0].id
  root_directory {
    path = "/users.${local.workspace_efs_user_volume}"
    creation_info {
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
  tags = merge(local.combined_tags, { Name = "${local.resource_name_prefix}-users" })
}

resource "aws_efs_access_point" "namespaces" {
  for_each = toset(local.workspace_efs_ns_shared)

  file_system_id = module.workspace_efs[0].id
  root_directory {
    path = "/ns.${local.workspace_efs_ns_volume}.${each.key}"
    creation_info {
      owner_uid = 0
      owner_gid = tonumber(local.workspace_ns_gids[each.key])
      # Owned by root, which no workspace runs as, so no member owns the root and none can
      # chmod, chown or remove it. Setgid (2): what members create inherits the namespace
      # gid, so the rest of the namespace can reach it. rwx for owner and group (7, 7),
      # nothing for others (0): only the namespace's members get in.
      permissions = "2770"
    }
  }
  tags = merge(local.combined_tags, { Name = "${local.resource_name_prefix}-ns-${each.key}" })
}

# ── Termination protection ────────────────────────────────────────────────────
# With no volume left, the plan holds no handle on the file system, so it finds a live one
# by its Name tag (unique: the prefix carries the cluster's random postfix) and refuses.
data "aws_resourcegroupstaggingapi_resources" "workspace_efs" {
  count = !local.workspace_efs_enabled && var.workspace_shared_storage_termination_protection == "enabled" ? 1 : 0

  resource_type_filters = ["elasticfilesystem:file-system"]
  tag_filter {
    key    = "Name"
    values = ["${local.resource_name_prefix}-efs"]
  }

  lifecycle {
    postcondition {
      condition     = length(self.resource_tag_mapping_list) == 0
      error_message = "Removing the last workspace_volumes_efs volume deletes the EFS file system ${try(self.resource_tag_mapping_list[0].resource_arn, "")} and every file on it, which workspace_shared_storage_termination_protection refuses. Keep a volume, or set workspace_shared_storage_termination_protection to \"disabled\" for this change; AWS Backup keeps the file system's daily backups for 35 days."
    }
  }
}

# ── PersistentVolume sources ──────────────────────────────────────────────────
# "<namespace>/<claim>" => the source of the claim's PersistentVolume: the file system
# and the access point.
# The "iam" mount option makes the CSI node plugin authenticate the mount with its own
# IAM role (iam.tf), the one role the file system policy lets workspaces mount with. Mounts
# through an access point always use TLS, so "tls" need not be set.
locals {
  workspace_efs_pv_sources = merge([
    for ns, claims in local.workspace_ns_claims : {
      for c in claims : "${ns}/${c}" => {
        csi = {
          driver       = "efs.csi.aws.com"
          volumeHandle = "${module.workspace_efs[0].id}::${local.workspace_efs_claims[c].sharing == "user" ? one(aws_efs_access_point.users[*].id) : aws_efs_access_point.namespaces[ns].id}"
        }
        mountOptions = ["iam"]
      } if contains(keys(local.workspace_efs_claims), c)
    }
  ]...)
}
