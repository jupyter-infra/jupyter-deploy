# FSx for Lustre volumes (workspace_volumes_fsx): one FSx for Lustre file system holding
# every volume. FSx has no access points, so the template creates the roots itself:
#   /users.<volume>/<uid>          sharing = "user": as on EFS, /users.<volume> is
#                                  root:root 1777, the card's init container creates the
#                                  owner's 0700 entry, mounted at ~/<mount point>.
#   /namespaces.<volume>/<gid>/    sharing = "namespace": <jd uid>:<namespace gid> 2770,
#                                  mounted at ~/<mount point> (a Lustre subdirectory mount,
#                                  so a namespace's claim reaches its own directory only).
#                                  /namespaces.<volume> is <jd uid>:root 0755: no member
#                                  can create, chmod or squat a namespace's directory.
# Root squash is always on: no client, workspace or not, acts as root on the file system.
# Two scaffold Jobs create the roots on a platform node (charts/fsx-scaffold, installed and
# uninstalled by local-fsx-scaffold.sh.tftpl):
#   root  - the parents, as root, when a volume is declared: the script exempts only the
#           Job's node from root squash (NoSquashNids) for the Job's duration, and the Job
#           proves the exemption holds (writes and removes a flag file as root) first.
#   teams - each namespace's directory, as the jd uid with the namespace gid as its primary
#           group (so the directory gets that group), when a namespace or volume is added.
# Neither ever changes an existing directory's contents. The claims render after both.
# Lustre trusts the uid a client asserts: what keeps a workspace from acting as another
# user is the cluster's admission controls (pinned identities, locked volumes), and what
# keeps a workspace process from being a client itself is the workspace-egress
# NetworkPolicy (no Lustre port) and the cards' sysctl (no port below 1024, which the
# file servers require of a client).
locals {
  workspace_fsx_enabled = length(var.workspace_volumes_fsx) > 0

  # volume name => its claim, sharing mode and default mount point.
  workspace_fsx_volumes = {
    for v in var.workspace_volumes_fsx : v["name"] => {
      kind        = "fsx"
      claim       = "fsx-${v["name"]}"
      sharing     = lookup(v, "sharing", "namespace")
      mount_point = lookup(v, "default_mount_point", v["name"])
    }
  }
  workspace_fsx_claims = { for name, v in local.workspace_fsx_volumes : v.claim => v }

  workspace_fsx_user_volume = try([for n, v in local.workspace_fsx_volumes : n if v.sharing == "user"][0], "")
  workspace_fsx_ns_volume   = try([for n, v in local.workspace_fsx_volumes : n if v.sharing == "namespace"][0], "")

  # The parents, created as root, and the namespace directories, created as the jd uid.
  workspace_fsx_user_root = local.workspace_fsx_user_volume != "" ? "users.${local.workspace_fsx_user_volume}" : ""
  workspace_fsx_ns_root   = local.workspace_fsx_ns_volume != "" ? "namespaces.${local.workspace_fsx_ns_volume}" : ""
  workspace_fsx_ns_dirs = {
    for ns, claims in local.workspace_ns_claims : ns => {
      gid  = local.workspace_ns_gids[ns]
      path = "${local.workspace_fsx_ns_root}/${local.workspace_ns_gids[ns]}"
    } if anytrue([for c in claims : try(local.workspace_fsx_claims[c].sharing, "") == "namespace"])
  }

  workspace_fsx_root_squash = "65534:65534"
  # The tag holding the file system's capacity, read by the shrink guard (below).
  workspace_fsx_capacity_tag = "jupyter-deploy/storage-capacity-gib"
  # A busybox shell: mkdir, chown, chmod and stat are all the Jobs need.
  workspace_fsx_scaffold_image = "public.ecr.aws/docker/library/busybox:1.37"
}

module "workspace_fsx" {
  count  = local.workspace_fsx_enabled ? 1 : 0
  source = "./modules/fsx_lustre_file_system"

  name                       = "${local.resource_name_prefix}-fsx"
  security_group_description = "Lustre from the EKS cluster nodes to the workspace FSx file system"
  vpc_id                     = module.vpc.vpc_id
  # Single-AZ, in the first private subnet's zone; workspaces in other zones mount it
  # across zones (latency and transfer cost accepted).
  subnet_id                = module.vpc.private_subnet_ids[0]
  client_security_group_id = module.eks_cluster.cluster_security_group_id
  storage_capacity_gib     = var.workspace_storage_fsx_size_gib
  throughput_mibps_per_tib = var.workspace_storage_fsx_throughput_mibps_per_tib
  # The scaffold script (below) adds a node to NoSquashNids for one Job and removes it,
  # and removes any exemption a killed run left before doing anything else (its resource
  # reruns on the next apply).
  root_squash   = local.workspace_fsx_root_squash
  combined_tags = merge(local.combined_tags, { (local.workspace_fsx_capacity_tag) = tostring(var.workspace_storage_fsx_size_gib) })

  # Lustre trusts the uid a client asserts: no file server before workspace pods are fenced
  # off (workspaces.tf, the gate below). The module reads no data source, so nothing defers.
  depends_on = [helm_release.workspace_isolation, terraform_data.workspace_fsx_gate]
}

# ── Workload gate ─────────────────────────────────────────────────────────────
# Once workspace_isolation applies, no workspace pod may bind a port below 1024, the one
# thing Lustre asks of a client. A pod created before it keeps running as it was, so no FSx
# file system exists, and no apply goes on with one, while such a pod is left. Read after the
# release, so that no such pod can start in between (one admitted while the API servers still
# load the policy is caught by the egress policy, long before the file system exists); when the
# read only resolves at apply (a first upgrade), the gate still runs before the file system.
data "kubernetes_resources" "workspace_pods" {
  for_each = local.workspace_fsx_enabled ? local.workspace_guard_namespaces : toset([])

  api_version    = "v1"
  kind           = "Pod"
  namespace      = each.key
  label_selector = "workspace.jupyter.org/component=workspace"

  depends_on = [helm_release.workspace_isolation]
}

locals {
  workspace_fsx_unfenced = [
    for o in flatten([for ns, d in data.kubernetes_resources.workspace_pods : d.objects]) :
    "${o.metadata.namespace}/${o.metadata.name}"
    if !contains([for c in coalesce(try(o.spec.securityContext.sysctls, null), []) : "${try(c.name, "")}=${try(c.value, "")}"], "net.ipv4.ip_unprivileged_port_start=1024")
  ]
}

resource "terraform_data" "workspace_fsx_gate" {
  count = local.workspace_fsx_enabled ? 1 : 0

  # Changes, and so reruns the check at apply, whenever the read resolves only then.
  input = local.workspace_fsx_unfenced

  lifecycle {
    precondition {
      condition = length(local.workspace_fsx_unfenced) == 0
      error_message = format(
        "FSx volumes need every workspace pod off the ports below 1024 (Lustre trusts a client bound to one), but %d workspace pods predate the cards' sysctl, e.g. %s: a process there could act as any user on the file system. Clear their workspaces' security contexts (see the workspace_identity_pinned warning) and let them restart, or stop or delete them.",
        length(local.workspace_fsx_unfenced),
        join(", ", slice(local.workspace_fsx_unfenced, 0, min(length(local.workspace_fsx_unfenced), local.workspace_sharing_examples))),
      )
    }
  }
}

# ── Scaffolding ───────────────────────────────────────────────────────────────
# Each null_resource installs the fsx-scaffold chart (charts/fsx-scaffold), waits for its
# Job and uninstalls it (local-fsx-scaffold.sh.tftpl): a one-off, not a release to keep.
locals {
  workspace_fsx_scaffold_common = local.workspace_fsx_enabled ? {
    cluster_name   = module.eks_cluster.cluster_name
    region         = var.region
    file_system_id = module.workspace_fsx[0].id
    namespace      = local.release_namespaces.shared
    root_squash    = local.workspace_fsx_root_squash
    node_selector  = join(",", [for k, v in local.components_node_selector : "${k}=${v}"])
    chart          = abspath("${path.module}/../charts/fsx-scaffold")
  } : null
  workspace_fsx_scaffold_values = local.workspace_fsx_enabled ? {
    image = local.workspace_fsx_scaffold_image
    jdUid = local.workspace_jd_uid
    fileSystem = {
      id        = module.workspace_fsx[0].id
      dnsName   = module.workspace_fsx[0].dns_name
      mountName = module.workspace_fsx[0].mount_name
    }
    nodeSelector = local.components_node_selector
  } : null
}

resource "null_resource" "workspace_fsx_scaffold_root" {
  count = local.workspace_fsx_enabled && (local.workspace_fsx_user_root != "" || local.workspace_fsx_ns_root != "") ? 1 : 0

  triggers = {
    file_system_id = module.workspace_fsx[0].id
    user_root      = local.workspace_fsx_user_root
    ns_root        = local.workspace_fsx_ns_root
  }

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    command = templatefile("${path.module}/local-fsx-scaffold.sh.tftpl", merge(local.workspace_fsx_scaffold_common, {
      mode = "root"
      values = jsonencode(merge(local.workspace_fsx_scaffold_values, {
        mode           = "root"
        usersRoot      = local.workspace_fsx_user_root
        namespacesRoot = local.workspace_fsx_ns_root
      }))
    }))
  }

  depends_on = [
    aws_eks_addon.fsx_csi_driver,
    aws_eks_access_policy_association.admin_role,
    aws_eks_access_policy_association.admin_user,
    kubernetes_namespace_v1.shared,
  ]
}

resource "null_resource" "workspace_fsx_scaffold_teams" {
  count = local.workspace_fsx_enabled && length(local.workspace_fsx_ns_dirs) > 0 ? 1 : 0

  triggers = {
    file_system_id = module.workspace_fsx[0].id
    dirs           = join(",", sort([for ns, d in local.workspace_fsx_ns_dirs : d.path]))
  }

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    command = templatefile("${path.module}/local-fsx-scaffold.sh.tftpl", merge(local.workspace_fsx_scaffold_common, {
      mode = "teams"
      values = jsonencode(merge(local.workspace_fsx_scaffold_values, {
        mode       = "teams"
        namespaces = [for ns, d in local.workspace_fsx_ns_dirs : { name = ns, gid = d.gid, path = d.path }]
      }))
    }))
  }

  depends_on = [null_resource.workspace_fsx_scaffold_root, aws_eks_addon.fsx_csi_driver, kubernetes_namespace_v1.shared]
}

# ── PersistentVolume sources ──────────────────────────────────────────────────
# A namespace claim mounts its own directory as a Lustre subdirectory (the driver mounts
# <dnsname>@tcp:/<mountname>); the user claim mounts /users.<volume>. The volumeHandle only
# needs to be unique per PersistentVolume: the driver reads the attributes.
locals {
  workspace_fsx_pv_sources = merge([
    for ns, claims in local.workspace_ns_claims : {
      for c in claims : "${ns}/${c}" => {
        csi = {
          driver       = "fsx.csi.aws.com"
          volumeHandle = "${module.workspace_fsx[0].id}::${local.workspace_fsx_claims[c].sharing == "user" ? local.workspace_fsx_user_root : local.workspace_fsx_ns_dirs[ns].path}"
          volumeAttributes = {
            dnsname   = module.workspace_fsx[0].dns_name
            mountname = "${module.workspace_fsx[0].mount_name}/${local.workspace_fsx_claims[c].sharing == "user" ? local.workspace_fsx_user_root : local.workspace_fsx_ns_dirs[ns].path}"
          }
        }
        mountOptions = ["flock"]
      } if contains(keys(local.workspace_fsx_claims), c)
    }
  ]...)
}

# ── Termination protection ────────────────────────────────────────────────────
# The live file system, found by its Name tag: refuses removing the last volume, and a
# lower workspace_storage_fsx_size_gib, which the provider can only apply by replacing the
# file system (FSx grows in place, never shrinks). The module tags the file system with its
# capacity (local.workspace_fsx_capacity_tag), the one way to read it at plan: there is no
# Lustre file system data source.
data "aws_resourcegroupstaggingapi_resources" "workspace_fsx" {
  count = var.workspace_shared_storage_termination_protection == "enabled" ? 1 : 0

  resource_type_filters = ["fsx:file-system"]
  tag_filter {
    key    = "Name"
    values = ["${local.resource_name_prefix}-fsx"]
  }

  lifecycle {
    postcondition {
      condition     = local.workspace_fsx_enabled || length(self.resource_tag_mapping_list) == 0
      error_message = "Removing the last workspace_volumes_fsx volume deletes the FSx file system ${try(self.resource_tag_mapping_list[0].resource_arn, "")} and every file on it, which workspace_shared_storage_termination_protection refuses. Keep a volume, or set workspace_shared_storage_termination_protection to \"disabled\" for this change; FSx keeps a final backup."
    }
    postcondition {
      condition = !local.workspace_fsx_enabled || alltrue([
        for r in self.resource_tag_mapping_list :
        tonumber(lookup(r.tags, local.workspace_fsx_capacity_tag, "0")) <= var.workspace_storage_fsx_size_gib
      ])
      error_message = "FSx file systems grow but never shrink: lowering workspace_storage_fsx_size_gib to ${var.workspace_storage_fsx_size_gib} from ${try(self.resource_tag_mapping_list[0].tags[local.workspace_fsx_capacity_tag], "")} replaces the FSx file system ${try(self.resource_tag_mapping_list[0].resource_arn, "")}, deleting every file on it, which workspace_shared_storage_termination_protection refuses. Restore the size, or set workspace_shared_storage_termination_protection to \"disabled\" for this change; FSx keeps a final backup."
    }
  }
}

# ── Backups ───────────────────────────────────────────────────────────────────
# Destroy-time: delete the FSx backups `jd volume backup` took, as `jd down` deletes the EBS
# snapshots. FSx keeps a user-initiated backup after its file system is gone, and nothing else
# would delete it. The file system's final backup stays: FSx copies the file system's tags onto
# it, but only `jd volume backup` adds the VolumeName tag the query below requires.
#
# Not count-gated on FSx volumes, so that removing them never deletes the backups. The tag keys
# are literals rather than triggers: a changed trigger replaces this resource, which runs the
# reaper mid-apply. A failed list or delete fails the destroy; an already-deleted backup counts
# as success, so re-running `jd down` converges.
resource "null_resource" "reap_fsx_volume_backups" {
  triggers = {
    deployment_id = random_id.postfix.hex
    region        = var.region
  }

  provisioner "local-exec" {
    when        = destroy
    interpreter = ["/bin/bash", "-c"]
    command     = <<-EOT
      set -euo pipefail
      region="${self.triggers.region}"

      echo "Reaping FSx volume backups of deployment ${self.triggers.deployment_id}..."
      backups=$(aws fsx describe-backups --region "$region" \
        --filters "Name=backup-type,Values=USER_INITIATED" \
        --query "Backups[?Tags[?Key=='DeploymentId' && Value=='${self.triggers.deployment_id}'] && Tags[?Key=='VolumeName']].BackupId" \
        --output text)
      for backup in $backups; do
        if out=$(aws fsx delete-backup --region "$region" --backup-id "$backup" 2>&1); then
          echo "  Deleted backup: $backup"
        elif grep -q "BackupNotFound" <<<"$out"; then
          echo "  Already deleted: $backup"
        else
          echo "ERROR: failed to delete backup $backup: $out" >&2
          exit 1
        fi
      done
      echo "  FSx volume backup reaping complete."
    EOT
  }
}
