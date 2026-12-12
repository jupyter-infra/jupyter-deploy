# Workspace storage shared by every file system type: the volumes each card mounts,
# the claims the workspace-defaults chart binds per {namespace x volume}, and the guards
# that keep a change from dropping a claim a live workspace mounts. The file systems
# themselves live in workspace_storage_<type>.tf (EFS: workspace_storage_efs.tf).
locals {
  # A user volume mounts outside the home volume, at <root>/<mount point>: the image links
  # ~/<mount point> to the user's own directory in each directory under <root>.
  workspace_storage_user_mount_root = "/mnt/shared-storage"

  # card => its volumes references, parsed: efs-<volume>[:<mount point>].
  workspace_card_volume_refs = {
    for t in var.workspace_templates : t["name"] => [
      for raw in split(",", lookup(t, "volumes", "")) : {
        ref         = trimspace(raw)
        volume      = trimprefix(split(":", trimspace(raw))[0], "efs-")
        mount_point = length(split(":", trimspace(raw))) > 1 ? split(":", trimspace(raw))[1] : ""
      } if trimspace(raw) != ""
    ]
  }

  # card => the volumes it mounts, each at its card's mount point; undeclared
  # references are left to workspace_card_volume_errors.
  workspace_card_volume_mounts = {
    for card, refs in local.workspace_card_volume_refs : card => [
      for r in refs : merge(local.workspace_efs_volumes[r.volume], {
        mount_point = r.mount_point != "" ? r.mount_point : local.workspace_efs_volumes[r.volume].mount_point
      }) if contains(keys(local.workspace_efs_volumes), r.volume)
    ]
  }

  # Shown by the precondition on helm_release.workspace_defaults.
  workspace_card_volume_errors = concat(
    flatten([
      for card, refs in local.workspace_card_volume_refs : [
        for r in refs : "${card} mounts ${r.ref}, which no workspace_volumes_efs entry declares"
        if !contains(keys(local.workspace_efs_volumes), r.volume)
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
      if length(distinct([for r in refs : r.volume])) < length(refs)
    ],
    [
      for card, mounts in local.workspace_card_volume_mounts : "${card} mounts two volumes at the same mount point"
      if length(distinct([for m in mounts : m.mount_point])) < length(mounts)
    ],
  )

  # card => the operator volumes it pins (defaultVolumes). The volumes alone say what the
  # image links, so refreshing a workspace's spec.volumes refreshes everything it mounts.
  workspace_card_volumes = {
    for card, mounts in local.workspace_card_volume_mounts : card => [
      for m in mounts : {
        name                      = m.claim
        persistentVolumeClaimName = m.claim
        mountPath                 = m.sharing == "user" ? "${local.workspace_storage_user_mount_root}/${m.mount_point}" : "/home/jovyan/${m.mount_point}"
      }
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
    for key, sharing in local.workspace_storage_live_claims : "${split("/", key)[1]} (${sharing} to ${local.workspace_efs_claims[split("/", key)[1]].sharing})"
    if sharing != "" && contains(keys(local.workspace_efs_claims), split("/", key)[1]) && try(local.workspace_efs_claims[split("/", key)[1]].sharing, sharing) != sharing
  ])
}

# ── Stale volumes warning ─────────────────────────────────────────────────────
# The operator fills a workspace's spec.volumes from its card only while it is empty, and
# a card that pins its volumes refuses every start whose volumes differ. A workspace whose
# card changed its EFS volumes (added, removed or moved one) keeps the old ones and no
# longer starts until they are refilled.
# TODO: drop once the operator re-derives locked volumes from the card (jupyter-infra/jupyter-k8s#524).
locals {
  workspace_storage_stale = [
    for w in flatten([for ns, d in data.kubernetes_resources.live_workspaces : d.objects]) :
    "${w.metadata.namespace}/${w.metadata.name}"
    if contains(keys(local.workspace_card_volumes), try(w.spec.templateRef.name, "")) && length(coalesce(try(w.spec.volumes, null), [])) > 0 && (
      sort([
        for v in coalesce(try(w.spec.volumes, null), []) : "${try(v.persistentVolumeClaimName, "")}@${try(v.mountPath, "")}"
        if contains(keys(local.workspace_efs_claims), try(v.persistentVolumeClaimName, "")) || contains(keys(local.workspace_storage_live_claims), "${w.metadata.namespace}/${try(v.persistentVolumeClaimName, "")}")
        # Terraform evaluates both sides of &&: the lookup must not fail on its own.
      ]) != sort([for v in try(local.workspace_card_volumes[w.spec.templateRef.name], []) : "${v.persistentVolumeClaimName}@${v.mountPath}"])
    )
  ]
}

check "workspace_volumes_current" {
  assert {
    condition = length(local.workspace_storage_stale) == 0
    error_message = format(
      "%d workspaces mount other EFS volumes than their card now pins, so the operator refuses to start them again, e.g. %s%s. As a cluster admin, let the card refill them (a running workspace restarts): kubectl patch workspace <name> -n <namespace> --type json -p '[{\"op\":\"remove\",\"path\":\"/spec/volumes\"}]'. List the volumes with: kubectl get workspaces -A -o custom-columns=NAMESPACE:.metadata.namespace,NAME:.metadata.name,CARD:.spec.templateRef.name,CLAIMS:.spec.volumes[*].persistentVolumeClaimName.",
      length(local.workspace_storage_stale),
      join(", ", slice(local.workspace_storage_stale, 0, min(length(local.workspace_storage_stale), local.workspace_sharing_examples))),
      length(local.workspace_storage_stale) > local.workspace_sharing_examples ? " (and ${length(local.workspace_storage_stale) - local.workspace_sharing_examples} more)" : "",
    )
  }
}

# The chart values of the claims: the file system and the access point of each claim.
locals {
  workspace_storage_values = {
    fileSystemId = try(module.workspace_efs[0].id, "")
    claims = flatten([
      for ns, claims in local.workspace_ns_claims : [
        for c in claims : {
          namespace     = ns
          claim         = c
          sharing       = local.workspace_efs_claims[c].sharing
          accessPointId = local.workspace_efs_claims[c].sharing == "user" ? one(aws_efs_access_point.users[*].id) : aws_efs_access_point.namespaces[ns].id
        }
      ]
    ])
  }
}
