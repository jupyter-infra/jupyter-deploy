# Workspace storage shared by every volume type: the volumes each card mounts, the
# claims the workspace-defaults chart binds per {namespace x volume}, and the guards
# that keep a change from dropping a claim a live workspace mounts. The storage itself
# lives in workspace_storage_<type>.tf: the POSIX file systems (efs, s3files, fsx), one
# of each at most, and the S3 buckets workspaces mount read-only (s3).
locals {
  # The POSIX identity of the deployment itself, never a user's: the floor of the range the
  # operator leaves to deployers, which it never allocates. It owns what no member may own:
  # the FSx namespace directories (workspace_storage_fsx.tf) and the files of the S3 mounts
  # (workspace_storage_s3.tf). A namespace whose gid equals it fails the plan (workspaces.tf),
  # as a shared card runs as its namespace gid.
  workspace_jd_uid = 1343225856

  # Reference prefix => the variable declaring its volumes.
  workspace_storage_kinds = {
    efs     = "workspace_volumes_efs"
    s3files = "workspace_volumes_s3files"
    fsx     = "workspace_volumes_fsx"
    s3own   = "workspace_volumes_s3_owned"
    s3ext   = "workspace_volumes_s3_external"
  }

  # claim ("<kind>-<name>") => the volume: kind, sharing mode ("namespace" or "user" on
  # the file systems, "bucket" on the S3 mounts), default mount point.
  workspace_storage_volumes = merge(
    local.workspace_efs_claims,
    local.workspace_s3files_claims,
    local.workspace_fsx_claims,
    local.workspace_s3_claims,
  )
  # The kinds workspaces mount read-only.
  workspace_storage_read_only_kinds = ["s3own", "s3ext"]

  # card => its volumes references, parsed: <kind>-<volume>[:<mount point>].
  workspace_card_volume_refs = {
    for t in var.workspace_templates : t["name"] => [
      for raw in split(",", lookup(t, "volumes", "")) : {
        ref         = trimspace(raw)
        claim       = split(":", trimspace(raw))[0]
        kind        = split("-", trimspace(raw))[0]
        mount_point = length(split(":", trimspace(raw))) > 1 ? split(":", trimspace(raw))[1] : ""
      } if trimspace(raw) != ""
    ]
  }

  # card => the volumes it mounts, each at its card's mount point; undeclared
  # references are left to workspace_card_volume_errors.
  workspace_card_volume_mounts = {
    for card, refs in local.workspace_card_volume_refs : card => [
      for r in refs : merge(local.workspace_storage_volumes[r.claim], {
        mount_point = r.mount_point != "" ? r.mount_point : local.workspace_storage_volumes[r.claim].mount_point
      }) if contains(keys(local.workspace_storage_volumes), r.claim)
    ]
  }

  # Shown by the precondition on helm_release.workspace_defaults.
  workspace_card_volume_errors = concat(
    flatten([
      for card, refs in local.workspace_card_volume_refs : [
        for r in refs : "${card} mounts ${r.ref}, which no ${lookup(local.workspace_storage_kinds, r.kind, "workspace_volumes_*")} entry declares"
        if !contains(keys(local.workspace_storage_volumes), r.claim)
      ]
    ]),
    flatten([
      for card, mounts in local.workspace_card_volume_mounts : [
        for m in mounts : "${card} is a shared card and cannot mount ${m.claim}, whose sharing is \"user\""
        if m.sharing == "user" && lookup(local.workspace_template_configs[card][0], "access", "private") == "shared"
      ]
    ]),
    [
      for card, refs in local.workspace_card_volume_refs : "${card} mounts a volume twice"
      if length(distinct([for r in refs : r.claim])) < length(refs)
    ],
    [
      for card, mounts in local.workspace_card_volume_mounts : "${card} mounts two volumes at the same mount point"
      if length(distinct([for m in mounts : m.mount_point])) < length(mounts)
    ],
  )

  # For each card, the volumes every workspace created from it mounts (the card's
  # defaultVolumes), each at ~/<mount point>. A per-user volume mounts only the owner's
  # directory, <volume root>/<uid>: the operator fills in the uid when the workspace is
  # created, and the card's init container creates the directory
  # (charts/workspace-defaults/files/user-directories.sh). The S3 mounts mount read-only;
  # the other volumes leave readOnly unset, so the volumes their workspaces pin stay as
  # they were.
  workspace_card_volumes = {
    for card, mounts in local.workspace_card_volume_mounts : card => [
      for m in mounts : merge(
        {
          name                      = m.claim
          persistentVolumeClaimName = m.claim
          mountPath                 = "/home/jovyan/${m.mount_point}"
        },
        m.sharing == "user" ? { subPath = "{{ .User.Uid }}" } : {},
        contains(local.workspace_storage_read_only_kinds, m.kind) ? { readOnly = true } : {},
      )
    ]
  }

  # For each card, the names of its per-user volumes (sharing = "user"), e.g.
  # { jupyterlab = ["efs-home"], jupyterlab-shared = [] }.
  # A workspace only mounts its owner's directory of such a volume (subPath above), and
  # that directory must exist before the workspace starts: the card's init container
  # mounts the whole volume and creates it (charts/workspace-defaults, userVolumes).
  workspace_card_user_volumes = {
    for card, mounts in local.workspace_card_volume_mounts : card => [
      for m in mounts : m.claim if m.sharing == "user"
    ]
  }

  # namespace => the claims its cards mount. Plan-known, as the access points and the
  # chart's claims follow it.
  workspace_ns_claims = {
    for ns, cards in local.workspace_ns_cards : ns => distinct(flatten([
      for card in cards : [for m in local.workspace_card_volume_mounts[card] : m.claim]
    ]))
  }
  workspace_storage_claim_keys = flatten([
    for ns, claims in local.workspace_ns_claims : [for c in claims : "${ns}/${c}"]
  ])
}

# ── Removal and sharing guards ────────────────────────────────────────────────
# The claims the chart rendered, read from their PersistentVolumes (cluster-scoped, so
# one read), by the label only the chart sets: Helm rewrites app.kubernetes.io/managed-by.
# Behind the same marker as the workspace reads, so it resolves at plan (workspaces.tf).
data "kubernetes_resources" "storage_volumes" {
  api_version    = "v1"
  kind           = "PersistentVolume"
  label_selector = "workspace.jupyter.org/shared-storage"

  depends_on = [terraform_data.operator_installed]
}

locals {
  # "<namespace>/<claim>" => the sharing mode the claim was rendered with ("" if unlabeled).
  workspace_storage_live_claims = {
    for pv in data.kubernetes_resources.storage_volumes.objects :
    "${try(pv.spec.claimRef.namespace, "")}/${try(pv.spec.claimRef.name, "")}" => lookup(pv.metadata.labels, "workspace.jupyter.org/shared-storage-sharing", "")
  }

  # Removing a volume, or every card that brings it to a namespace, removes the claim the
  # workspaces there mount. Refuse while a workspace still mounts a rendered claim the
  # change removes; claims the template never rendered are not its to guard. Checked by
  # the precondition on helm_release.workspace_defaults (the reads resolve at plan).
  workspace_storage_claims_dropped_in_use = [
    for w in flatten([for ns, d in data.kubernetes_resources.live_workspaces : d.objects]) :
    "${w.metadata.namespace}/${w.metadata.name}"
    if length([
      # try() returns a present but null volumes list as null, not as the fallback.
      for v in coalesce(try(w.spec.volumes, null), []) : v
      if contains(keys(local.workspace_storage_live_claims), "${w.metadata.namespace}/${try(v.persistentVolumeClaimName, "")}") && !contains(local.workspace_storage_claim_keys, "${w.metadata.namespace}/${try(v.persistentVolumeClaimName, "")}")
    ]) > 0
  ]

  # A claim's PersistentVolume pins its access point (spec.csi.volumeHandle is immutable),
  # and the sharing mode picks the access point: a volume keeps its mode for its lifetime.
  workspace_storage_sharing_changed = distinct([
    for key, sharing in local.workspace_storage_live_claims : "${split("/", key)[1]} (${sharing} to ${local.workspace_storage_volumes[split("/", key)[1]].sharing})"
    if sharing != "" && contains(keys(local.workspace_storage_volumes), split("/", key)[1]) && try(local.workspace_storage_volumes[split("/", key)[1]].sharing, sharing) != sharing
  ])

  # The rest of a PersistentVolume's source is immutable too (spec.csi): a claim keeps its
  # file system, access point, directory or bucket for its lifetime. A change would fail
  # mid-apply on the chart; refuse it at plan instead. When the apply itself creates or
  # replaces the file system or access point, the new handle is not known at plan, so
  # Terraform runs this check during the apply instead.
  #
  # Claims whose sharing mode changed are skipped here. Switching a volume between "user"
  # and "namespace" always moves its source too (another access point or directory), so
  # this check would refuse it as well, with a vaguer message. The sharing check above
  # already refuses that change and says why, so it alone reports it.
  workspace_storage_live_handles = {
    for pv in data.kubernetes_resources.storage_volumes.objects :
    "${try(pv.spec.claimRef.namespace, "")}/${try(pv.spec.claimRef.name, "")}" => try(pv.spec.csi.volumeHandle, "")
  }
  workspace_storage_source_changed = [
    for c in local.workspace_storage_values.claims : "${c.namespace}/${c.claim}"
    if lookup(local.workspace_storage_live_handles, "${c.namespace}/${c.claim}", c.csi.volumeHandle) != c.csi.volumeHandle
    && contains(["", c.sharing], lookup(local.workspace_storage_live_claims, "${c.namespace}/${c.claim}", ""))
  ]
}

# ── Stale volumes warning ─────────────────────────────────────────────────────
# The operator fills a workspace's spec.volumes from its card only while it is empty, and
# a card that pins its volumes refuses every start whose volumes differ. A workspace whose
# card changed its volumes (added, removed or moved one) keeps the old ones and no
# longer starts until they are refilled.
# TODO: drop once the operator re-derives locked volumes from the card (jupyter-infra/jupyter-k8s#524).
locals {
  workspace_storage_stale = [
    for w in flatten([for ns, d in data.kubernetes_resources.live_workspaces : d.objects]) :
    "${w.metadata.namespace}/${w.metadata.name}"
    if contains(keys(local.workspace_card_volumes), try(w.spec.templateRef.name, "")) && length(coalesce(try(w.spec.volumes, null), [])) > 0 && (
      sort([
        for v in coalesce(try(w.spec.volumes, null), []) : "${try(v.persistentVolumeClaimName, "")}@${try(v.mountPath, "")}"
        if contains(keys(local.workspace_storage_volumes), try(v.persistentVolumeClaimName, "")) || contains(keys(local.workspace_storage_live_claims), "${w.metadata.namespace}/${try(v.persistentVolumeClaimName, "")}")
        # Terraform evaluates both sides of &&: the lookup must not fail on its own.
      ]) != sort([for v in try(local.workspace_card_volumes[w.spec.templateRef.name], []) : "${v.persistentVolumeClaimName}@${v.mountPath}"])
    )
  ]
}

check "workspace_volumes_current" {
  assert {
    condition = length(local.workspace_storage_stale) == 0
    error_message = format(
      "%d workspaces mount other volumes than their card now pins, so the operator refuses to start them again, e.g. %s%s. As a cluster admin, let the card refill them (a running workspace restarts): kubectl patch workspace <name> -n <namespace> --type json -p '[{\"op\":\"remove\",\"path\":\"/spec/volumes\"}]'. List the volumes with: kubectl get workspaces -A -o custom-columns=NAMESPACE:.metadata.namespace,NAME:.metadata.name,CARD:.spec.templateRef.name,CLAIMS:.spec.volumes[*].persistentVolumeClaimName.",
      length(local.workspace_storage_stale),
      join(", ", slice(local.workspace_storage_stale, 0, min(length(local.workspace_storage_stale), local.workspace_sharing_examples))),
      length(local.workspace_storage_stale) > local.workspace_sharing_examples ? " (and ${length(local.workspace_storage_stale) - local.workspace_sharing_examples} more)" : "",
    )
  }
}

# The claims list passed to the workspace-defaults chart (sharedStorage.claims), which
# renders one PersistentVolume and its claim per entry: one entry per claim the cards
# of each namespace mount.
locals {
  # Per type, "<namespace>/<claim>" => the claim's csi source and mount options.
  workspace_storage_pv_sources = {
    efs     = local.workspace_efs_pv_sources
    s3files = local.workspace_s3files_pv_sources
    fsx     = local.workspace_fsx_pv_sources
    s3own   = local.workspace_s3_pv_sources
    s3ext   = local.workspace_s3_pv_sources
  }
  workspace_storage_values = {
    claims = flatten([
      for ns, claims in local.workspace_ns_claims : [
        for c in claims : merge(
          {
            # Name the PersistentVolume (<claim>.<namespace>) and fill its claimRef,
            # which reserves it for this claim alone.
            namespace = ns
            claim     = c
            # Only a PersistentVolume label, read back by the guard that refuses a
            # change of sharing mode (workspace_storage_sharing_changed).
            sharing = local.workspace_storage_volumes[c].sharing
          },
          # csi (driver, the handle naming the file system and its access point or
          # directory, attributes) and mountOptions: how the node mounts the volume.
          local.workspace_storage_pv_sources[local.workspace_storage_volumes[c].kind]["${ns}/${c}"],
        )
      ]
    ])
  }
}

# The volume inventory, for `jd volume` (manifest `volumes:`): one entry per declared volume,
# named by the claim cards mount it by, with the id of the file system or bucket holding it;
# a backup of one volume covers the whole file system. The storage inventory, for `jd health --storage`
# (manifest `storage:`): one entry per file system or bucket, listing the volumes it holds.
locals {
  workspace_storage_sharing_text = {
    user      = "One directory per user"
    namespace = "One directory per namespace"
  }
  workspace_storage_fs_inventory = {
    for kind, fs in {
      efs     = local.workspace_efs_volumes
      fsx     = local.workspace_fsx_volumes
      s3files = local.workspace_s3files_volumes
      } : kind => [
      for name in sort(keys(fs)) : {
        name        = fs[name].claim
        volume_id   = local.workspace_storage_fs_ids[kind]
        mount_point = "~/${fs[name].mount_point}"
        description = "${local.workspace_storage_sharing_text[fs[name].sharing]}, at ~/${fs[name].mount_point} by default"
      }
    ]
  }
  workspace_storage_fs_ids = {
    efs     = try(module.workspace_efs[0].id, "")
    fsx     = try(module.workspace_fsx[0].id, "")
    s3files = try(module.workspace_s3files[0].id, "")
  }
  workspace_storage_s3_inventory = [
    for claim in sort(keys(local.workspace_s3_sources)) : {
      name        = claim
      volume_id   = local.workspace_s3_sources[claim].bucket_name
      mount_point = "~/${local.workspace_s3_claims[claim].mount_point}"
      description = "Objects ${local.workspace_s3_sources[claim].keys_prefix == "" ? "of the bucket" : "under ${local.workspace_s3_sources[claim].keys_prefix}"}, read-only, at ~/${local.workspace_s3_claims[claim].mount_point} by default"
    }
  ]

  # Claims per bucket: several S3 volumes may mount one bucket.
  workspace_storage_s3_bucket_claims = {
    for claim in sort(keys(local.workspace_s3_sources)) : local.workspace_s3_sources[claim].bucket_name => claim...
  }
  workspace_storage_inventory = concat(
    [
      for kind, storage in {
        efs     = { name = "AWS EFS", detail = "NFS file system" }
        fsx     = { name = "AWS FSx", detail = "Lustre file system" }
        s3files = { name = "S3Files Bucket", detail = "NFS file system" }
        } : {
        name       = storage.name
        detail     = storage.detail
        storage_id = local.workspace_storage_fs_ids[kind]
        type       = kind
        volumes    = [for v in local.workspace_storage_fs_inventory[kind] : v.name]
      } if length(local.workspace_storage_fs_inventory[kind]) > 0
    ],
    [
      for bucket in sort(keys(local.workspace_storage_s3_bucket_claims)) : {
        name = "S3 Bucket"
        # An owned bucket is always in the deploying account, so an account id alone means external.
        detail = (
          startswith(local.workspace_storage_s3_bucket_claims[bucket][0], "s3own-") ? "read-only" :
          local.workspace_s3_sources[local.workspace_storage_s3_bucket_claims[bucket][0]].owner == data.aws_caller_identity.current.account_id ? "read-only (external)" :
          "read-only (${local.workspace_s3_sources[local.workspace_storage_s3_bucket_claims[bucket][0]].owner})"
        )
        storage_id = bucket
        type       = "s3"
        volumes    = local.workspace_storage_s3_bucket_claims[bucket]
      }
    ],
  )
}
