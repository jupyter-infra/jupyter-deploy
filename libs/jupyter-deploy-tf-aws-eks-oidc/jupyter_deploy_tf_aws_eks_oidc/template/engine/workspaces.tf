locals {
  access_strategy_name    = "oauth-access-strategy"
  workspace_storage_class = "ebs-sc"
  # The app a card runs when its config sets none.
  workspace_default_app = "jupyterlab"
  # The card with alias jupyterlab: the default card of every namespace
  # (workspace_builtin_validations.tf).
  workspace_default_card = lookup(local.workspace_builtin_cards, "jupyterlab", "")
  # The apps reached over SSH, which run the VS Code image.
  workspace_remote_access_apps = ["vscode", "kirocrew"]
  # Remote access (images, WebSocket strategy, token signing) exists while a pool lists a card
  # of one of them: a card no pool lists is dormant, so the preset's cards build nothing.
  workspace_remote_access_enabled = anytrue([
    for b in values(local.workspace_template_bindings) : contains(local.workspace_remote_access_apps, b.app)
  ])
  # The sharing types each workspace_templates access value pins on its workspaces.
  workspace_access_types = {
    private = { accessType = "OwnerOnly", ownershipType = "OwnerOnly" }
    shared  = { accessType = "Public", ownershipType = "Public" }
  }
  workspace_app_port = 8888
  # Ports the workspace-ingress NetworkPolicy admits: the application port from the
  # Traefik pods and the operator namespace, plus the remote access sidecar's from the Traefik pods.
  workspace_ingress_router_ports   = concat([local.workspace_app_port], local.workspace_remote_access_enabled ? [local.remote_access_sidecar_port] : [])
  workspace_ingress_operator_ports = [local.workspace_app_port]
  # Labels the aws-oidc chart sets on its Traefik Deployment; the router namespace's other
  # components (web app, Authmiddleware, oauth2-proxy, Dex) never reach workspace pods.
  workspace_ingress_router_pod_labels = { app = "traefik", component = "router" }
}

# The jupyter-k8s chart that enforces what every card pins (sharing types, security
# contexts, volumes) and resolves the user volumes' subPath templates (0.5.1): an older
# CRD prunes those fields, so the pins would silently not apply. helm.tf checks the result in the operator release's precondition.
module "operator_chart_floor_template_policies" {
  source        = "./modules/chart_floor"
  chart_version = var.workspace_operator_chart_version
  floor         = [0, 5, 1]
}

# ── Workspace namespaces ──────────────────────────────────────────────────────
# Empty var.workspace_namespaces = single namespace: "default" grants every team
# in oauth_allowed_teams. Non-empty = one namespace per entry, granted to its own
# teams only; "default" takes part only when listed.
locals {
  workspace_multi_ns = length(var.workspace_namespaces) > 0

  # Grouped (e...) so a duplicate name reaches the variable validation instead
  # of crashing this comprehension with a raw "Duplicate object key" error.
  workspace_ns_entries = { for e in var.workspace_namespaces : lookup(e, "name", "") => e... }

  # Ordered: the first entry is the default namespace of the web app and the CLI.
  workspace_ns_names = local.workspace_multi_ns ? distinct([for e in var.workspace_namespaces : lookup(e, "name", "")]) : ["default"]

  # Namespaces terraform creates; the built-in "default" is only labeled.
  workspace_ns_created = [for ns in local.workspace_ns_names : ns if ns != "default"]

  # namespace => ["org:team", ...]
  workspace_ns_teams = local.workspace_multi_ns ? {
    for ns, es in local.workspace_ns_entries : ns => distinct([
      for raw in split(",", lookup(es[0], "teams", "")) : trimspace(raw) if trimspace(raw) != ""
    ])
  } : { default = var.oauth_allowed_teams }

  # namespace => the cards its entry lists in templates, on top of the default card
  # every namespace offers. With workspace_namespaces empty, "default" offers every card.
  workspace_ns_templates_listed = {
    for ns, es in local.workspace_ns_entries : ns => [
      for raw in split(",", lookup(es[0], "templates", "")) : trimspace(raw) if trimspace(raw) != ""
    ]
  }
  workspace_ns_template_requests = local.workspace_multi_ns ? {
    for ns, listed in local.workspace_ns_templates_listed : ns => distinct(listed)
  } : { default = [for t in var.workspace_templates : t["name"]] }

  # namespace => the cards it offers, the default first. A card no pool lists is dormant
  # and offered nowhere. Built from variables only,
  # so plan-known: it decides which namespaces get which storage claims.
  workspace_ns_cards = {
    for ns, requested in local.workspace_ns_template_requests : ns => [
      for name in distinct(concat([local.workspace_default_card], requested)) : name
      if contains(keys(local.workspace_template_bindings), name)
    ]
  }

  # namespace => POSIX gid, the workspace.jupyter.org/posix-gid label the operator
  # resolves {{ .Namespace.Gid }} from: the group owning the namespace's shared files,
  # and the identity its shared workspaces run as. A hash of the name into the upper
  # range the operator leaves to deployers, [1343225856, 2147483647], unless the
  # entry sets gid.
  workspace_ns_gids = {
    for ns in local.workspace_ns_names : ns => try(
      local.workspace_ns_entries[ns][0]["gid"],
      tostring(parseint(substr(sha256("jupyter-deploy/namespace/${ns}"), 0, 8), 16) % 804257792 + 1343225856),
    )
  }
  workspace_ns_gid_collisions = [
    for gid, names in { for ns, gid in local.workspace_ns_gids : gid => ns... } :
    format("%s share %s", join(", ", names), gid) if length(names) > 1
  ]

  workspace_ns_teams_unlisted = distinct([
    for team in flatten(values(local.workspace_ns_teams)) : team
    if !contains(var.oauth_allowed_teams, team)
  ])

  # Created names a template release installs into: Terraform would own (and on
  # removal delete) a platform namespace. The kube-*/jupyter-k8s-* prefixes are a
  # variable validation; this check needs local.release_namespaces.
  workspace_ns_reserved = [
    for ns in local.workspace_ns_created : ns if contains(values(local.release_namespaces), ns)
  ]
}

# The posix-gid labels live in the cluster: a namespace's gid must never change, as its
# shared files and its shared workspaces' files carry it.
data "kubernetes_resources" "gid_namespaces" {
  api_version    = "v1"
  kind           = "Namespace"
  label_selector = "workspace.jupyter.org/posix-gid"

  # Resolves at plan, like the workspace reads (see terraform_data.operator_installed).
  depends_on = [terraform_data.operator_installed]
}

locals {
  # namespace => live gid, for the namespaces whose gid this change would alter.
  workspace_ns_gids_changed = {
    for n in data.kubernetes_resources.gid_namespaces.objects : n.metadata.name => n.metadata.labels["workspace.jupyter.org/posix-gid"]
    if lookup(local.workspace_ns_gids, n.metadata.name, n.metadata.labels["workspace.jupyter.org/posix-gid"]) != n.metadata.labels["workspace.jupyter.org/posix-gid"]
  }
}

# The web app discovers workspace namespaces by this label; the operator reads the
# posix-gid label.
resource "kubernetes_namespace_v1" "workspaces" {
  for_each = toset(local.workspace_ns_created)

  metadata {
    name = each.key
    labels = {
      "app.kubernetes.io/managed-by"             = "jupyter-deploy"
      "workspace.jupyter.org/workspaces-enabled" = "true"
      "workspace.jupyter.org/posix-gid"          = local.workspace_ns_gids[each.key]
    }
  }

  lifecycle {
    precondition {
      condition     = length(local.workspace_ns_gid_collisions) == 0
      error_message = "workspace namespaces need distinct gids: ${join("; ", local.workspace_ns_gid_collisions)}. Set gid on one of the workspace_namespaces entries."
    }
    precondition {
      condition     = !contains(keys(local.workspace_ns_gids_changed), each.key)
      error_message = "the gid of namespace ${each.key} would change from ${lookup(local.workspace_ns_gids_changed, each.key, "")}, which would cut its members off their shared files: restore the entry's gid."
    }
  }

  # Same lifetime guards as kubernetes_namespace_v1.shared (helm.tf).
  depends_on = [aws_eks_access_policy_association.admin_role, aws_eks_access_policy_association.admin_user, aws_eks_node_group.platform, helm_release.karpenter]
}

# Labels the built-in "default" namespace without owning it: destroy only strips
# the label.
resource "kubernetes_labels" "default_namespace" {
  count = contains(local.workspace_ns_names, "default") ? 1 : 0

  api_version = "v1"
  kind        = "Namespace"
  metadata {
    name = "default"
  }
  labels = {
    "workspace.jupyter.org/workspaces-enabled" = "true"
    "workspace.jupyter.org/posix-gid"          = local.workspace_ns_gids["default"]
  }

  lifecycle {
    precondition {
      condition     = !contains(keys(local.workspace_ns_gids_changed), "default")
      error_message = "the gid of namespace default would change from ${lookup(local.workspace_ns_gids_changed, "default", "")}, which would cut its members off their shared files: restore the entry's gid."
    }
  }

  depends_on = [aws_eks_access_policy_association.admin_role, aws_eks_access_policy_association.admin_user, aws_eks_node_group.platform]
}

# Destroy-time hook: delete operator-managed Workspaces and WorkspaceTemplates
# BEFORE the operator and its nodes are torn down. These CRs carry operator
# finalizers; if the operator dies first, Helm's uninstall of workspace-defaults /
# workspace-router blocks on a finalizer nothing can clear and times out with
# "context deadline exceeded".
#
# Destroy ordering (via depends_on, which on destroy runs in reverse):
#   this script runs (delete CRs, wait for operator to clear finalizers)
#     → Helm releases uninstall (CRs already gone → no-op)
#       → node groups + operator + cluster destroyed
resource "null_resource" "destroy_workspaces" {
  triggers = {
    cluster_name = local.cluster_name
    region       = var.region
  }

  # Rendered at destroy time, not stored in triggers: a replacement would run this
  # script, deleting every workspace, during `jd up` (see null_resource.wait_for_lb_cleanup).
  provisioner "local-exec" {
    when        = destroy
    interpreter = ["/bin/bash", "-c"]
    quiet       = true
    command = templatefile("${path.module}/local-destroy-workspaces.sh.tftpl", {
      cluster_name = self.triggers.cluster_name
      region       = self.triggers.region
    })
  }

  lifecycle {
    # Older deployments still hold the rendered script in their state's triggers: ignore
    # it, so dropping it does not replace the resource and delete every workspace.
    # Drop at v1.0.
    ignore_changes = [triggers["script"]]
  }

  # On destroy this runs FIRST (before any of these are torn down). We depend only
  # on platform-layer helm.tf resources; each of them pins the platform node group,
  # cluster and caller access associations, so everything the cleanup needs stays alive:
  #   - the operator (controller-manager) must run to clear finalizers — it is
  #     scheduled on the platform node group.
  #   - the script authenticates via `aws eks get-token`; without the cluster +
  #     caller access associations kubectl is "forbidden".
  #   - the shared namespace holds the CRs the script deletes.
  depends_on = [
    helm_release.jupyter_k8s,
    helm_release.workspace_router,
    helm_release.workspace_defaults,
    helm_release.github_rbac,
    kubernetes_namespace_v1.shared,
    kubernetes_namespace_v1.workspaces,
  ]
}

resource "helm_release" "github_rbac" {
  name             = "github-rbac"
  chart            = "${path.module}/../charts/github-rbac"
  namespace        = local.release_namespaces.shared
  create_namespace = false
  # Headroom over the 5-min provider default. No longer strictly necessary now
  # that destroy_workspaces clears the CRs and the addon/node ordering keeps the
  # operator alive through uninstall
  timeout = 600

  values = [
    yamlencode({
      allowedGroups = var.oauth_allowed_teams
      namespaceGrants = [
        for ns in local.workspace_ns_names : { name = ns, groups = local.workspace_ns_teams[ns] }
      ]
    })
  ]

  lifecycle {
    precondition {
      # Team-level: dex keeps only the allowlisted team names in the groups claim, so
      # a mapped team absent from oauth_allowed_teams never matches a login. Nesting
      # does not help: allowlisting a parent team never emits its child teams.
      condition     = length(local.workspace_ns_teams_unlisted) == 0
      error_message = "workspace_namespaces teams absent from oauth_allowed_teams, which no login can ever carry: ${join(", ", local.workspace_ns_teams_unlisted)}."
    }
    precondition {
      condition     = length(local.workspace_ns_reserved) == 0
      error_message = "workspace_namespaces must not name a namespace a platform component installs into (${join(", ", sort(distinct(values(local.release_namespaces))))}): ${join(", ", local.workspace_ns_reserved)}."
    }
  }

  # Ordering on the platform barrier (incl. optional logging) is inherited transitively
  # via helm_release.workspace_router, which depends_on null_resource.platform.
  # Teams get workspace access only once every namespace holds its cards: the operator
  # admits a workspace without a template when its namespace has no default one.
  depends_on = [kubernetes_namespace_v1.shared, kubernetes_namespace_v1.workspaces, helm_release.workspace_router, helm_release.workspace_defaults]
}

check "workspace_namespaces_cover_allowed_teams" {
  assert {
    condition = !local.workspace_multi_ns || length([
      for t in var.oauth_allowed_teams : t if !contains(flatten(values(local.workspace_ns_teams)), t)
    ]) == 0
    error_message = "oauth_allowed_teams entries mapped to no workspace_namespaces entry can log in but cannot create workspaces: ${join(", ", [for t in var.oauth_allowed_teams : t if !contains(flatten(values(local.workspace_ns_teams)), t)])}."
  }
}

# ── Workspace templates ───────────────────────────────────────────────────────
# One entry per UI card, rendered by charts/workspace-defaults, for each
# workspace_templates config a deployed pool lists in its `templates` key
# (the flags add the built-in cards by alias, platform_karpenter.tf). The entry supplies placement (nodeSelector/toleration on its role), the
# config supplies the app, shape, idle policy, and card copy; without that
# pairing, CPU workspaces could bind GPU nodes or GPU pods could land where no
# device is advertised.
locals {
  # Per-application card values; a config picks one through its app key.
  # workspace_remote_access.tf holds the vscode and kirocrew entries.
  workspace_apps = {
    jupyterlab = {
      displayName    = "JupyterLab"
      description    = "JupyterLab workspace with persistent EBS storage"
      imageUri       = module.app_jupyterlab[0].image_uri
      appType        = var.workspace_app_jupyterlab_app_type
      accessStrategy = local.access_strategy_name
      defaultResources = {
        requests = { cpu = "500m", memory = "1Gi" }
        limits   = { cpu = "2", memory = "4Gi" }
      }
      resourceBounds = {
        cpu    = { min = "100m", max = "8" }
        memory = { min = "256Mi", max = "32Gi" }
      }
      readinessProbe = { port = local.workspace_app_port, initialDelaySeconds = 2, periodSeconds = 3, failureThreshold = 30 }
      # JupyterLab reports its last activity on /api/status.
      idleDetection = { path = "/api/status", port = local.workspace_app_port, responseBodyPath = "last_activity", format = "RFC3339" }
      # The image's entrypoint.
      containerConfig = null
      # The chart's floor for the home volume.
      storageMinSize = null
    }
    vscode   = local.vscode_app
    kirocrew = local.kirocrew_app
  }

  # The deployment's idle policy around each app's activity report; null for an app
  # without one, which renders no idle policy at all.
  workspace_app_idle = {
    for app, a in local.workspace_apps : app => a.idleDetection == null ? null : {
      enabled           = var.workspaces_idle_shutdown_enabled
      timeoutMinutes    = var.workspaces_idle_shutdown_timeout_default
      minTimeoutMinutes = var.workspaces_idle_shutdown_timeout_min
      maxTimeoutMinutes = var.workspaces_idle_shutdown_timeout_max
      detection         = a.idleDetection
    }
  }

  # Each app's adjustable workspace: the shape a card starts from.
  workspace_base_cards = {
    for app, a in local.workspace_apps : app => {
      displayName      = a.displayName
      imageUri         = a.imageUri
      appType          = a.appType
      accessStrategy   = a.accessStrategy
      storageClassName = local.workspace_storage_class
      storageMinSize   = a.storageMinSize
      defaultResources = a.defaultResources
      resourceBounds   = a.resourceBounds
      readinessProbe   = a.readinessProbe
      containerConfig  = a.containerConfig
      # Bedrock client config (workspace_bedrock.tf); set in every namespace, as
      # the clients only lack credentials where Bedrock is off.
      baseEnv      = local.workspace_bedrock_env
      idleShutdown = local.workspace_app_idle[app]
    }
  }

  # Grouped (t...) so a duplicate name reaches the variable validation instead of
  # crashing this comprehension with a raw "Duplicate object key" error.
  workspace_template_configs = { for t in var.workspace_templates : t["name"] => t... }

  workspace_template_refs = flatten([
    for p in local.workspace_nodepools_normalized : [
      for raw in split(",", lookup(p, "templates", "")) : {
        pool_name        = p["name"]
        pool_role        = lookup(p, "role", "workspaces")
        pool_accelerated = lookup(p, "accelerator", "") != ""
        config_name      = trimspace(raw)
      } if trimspace(raw) != ""
    ]
  ])

  # Over every declared entry, so a dormant gpu pool naming a missing card fails too.
  workspace_template_dangling = flatten([
    for p in var.workspace_nodepools : [
      for raw in split(",", lookup(p, "templates", "")) : trimspace(raw)
      if trimspace(raw) != "" && !contains(keys(local.workspace_template_configs), trimspace(raw))
    ]
  ])

  # One rendered WorkspaceTemplate per referenced config, named by the config.
  # Multi-reference collapses to one template when every referencing pool
  # shares a role; differing roles hard-error via the precondition below, and
  # dangling names are filtered here so evaluation reaches that precondition
  # instead of crashing on a bad map index.
  workspace_template_bindings = {
    for name, refs in { for r in local.workspace_template_refs : r.config_name => r... } :
    name => {
      config      = local.workspace_template_configs[name][0]
      app         = lookup(local.workspace_template_configs[name][0], "app", local.workspace_default_app)
      role        = refs[0].pool_role
      roles       = distinct([for r in refs : r.pool_role])
      pools       = distinct([for r in refs : r.pool_name])
      accelerated = alltrue([for r in refs : r.pool_accelerated])
    } if contains(keys(local.workspace_template_configs), name)
  }

  # JupyterLab cards pin real-time collaboration (jupyter-server-documents) on shared cards and
  # off on private ones (applications/jupyterlab/jupyter-start.sh); other apps have none.
  workspace_card_rtc_env = {
    for name, b in local.workspace_template_bindings : name => b.app != "jupyterlab" ? [] : [
      { name = "JUPYTER_RTC_ENABLED", value = tostring(lookup(b.config, "access", "private") == "shared") }
    ]
  }

  # A config starts from its app's base card and overrides the identity, the
  # placement and the idle timeout. A config with a cpu pin also renders a fixed
  # shape (min == max on every axis: a GPU workspace owns its node, so cpu/memory
  # choice would only change which instance Karpenter buys).
  workspace_pool_templates = {
    for name, b in local.workspace_template_bindings : name => merge(
      local.workspace_base_cards[b.app],
      contains(keys(b.config), "cpu") ? {
        defaultResources = {
          requests = merge(
            { cpu = b.config["cpu"], memory = b.config["memory"] },
            contains(keys(b.config), "gpus") ? { "nvidia.com/gpu" = b.config["gpus"] } : {},
          )
          limits = merge(
            { cpu = b.config["cpu"], memory = b.config["memory"] },
            contains(keys(b.config), "gpus") ? { "nvidia.com/gpu" = b.config["gpus"] } : {},
          )
        }
        resourceBounds = merge(
          {
            cpu    = { min = b.config["cpu"], max = b.config["cpu"] }
            memory = { min = b.config["memory"], max = b.config["memory"] }
          },
          contains(keys(b.config), "gpus") ? { "nvidia.com/gpu" = { min = b.config["gpus"], max = b.config["gpus"] } } : {},
        )
      } : {},
      {
        name          = name
        isDefault     = name == local.workspace_default_card ? "true" : "false"
        accessType    = local.workspace_access_types[lookup(b.config, "access", "private")].accessType
        ownershipType = local.workspace_access_types[lookup(b.config, "access", "private")].ownershipType
        # The card's storage (workspace_storage.tf): the volumes, and the user volumes whose
        # directory its init container creates.
        volumes     = local.workspace_card_volumes[name]
        userVolumes = local.workspace_card_user_volumes[name]
        baseEnv     = concat(local.workspace_base_cards[b.app].baseEnv, local.workspace_card_rtc_env[name])
        # Locks the RTC entry: the operator refuses a workspace setting another value, and its
        # defaulting refills the entry when a workspace drops it.
        envRequirements = [for e in local.workspace_card_rtc_env[name] : { name = e.name, required = true, regex = "^${e.value}$" }]
        displayName     = lookup(b.config, "display_name", name)
        description     = lookup(b.config, "description", "${local.workspace_apps[b.app].displayName} workspace on the ${b.pools[0]} pool")
        nodeSelector    = { "jupyter-deploy/role" = b.role }
        tolerations = [
          { key = "jupyter-deploy/role", operator = "Equal", value = b.role, effect = "NoSchedule" }
        ]
        idleShutdown = local.workspace_app_idle[b.app] == null ? null : merge(
          local.workspace_app_idle[b.app],
          { timeoutMinutes = tonumber(lookup(b.config, "idle_minutes", var.workspaces_idle_shutdown_timeout_default)) },
        )
      },
    )
  }

  # One copy of each offered card per workspace namespace, so a template never
  # changes namespace and the shared namespace holds access strategies only.
  workspace_templates_placed_cards = flatten([
    for ns, cards in local.workspace_ns_cards : [
      for name in cards : merge(local.workspace_pool_templates[name], { namespace = ns })
    ]
  ])
  # The namespace and its gid, which the image names after it (applications/*/workspace-entrypoint.sh).
  workspace_templates_placed = [
    for t in local.workspace_templates_placed_cards : merge(t, {
      baseEnv = concat(t.baseEnv, [
        { name = "WORKSPACE_NAMESPACE", value = t.namespace },
        { name = "WORKSPACE_NAMESPACE_GID", value = local.workspace_ns_gids[t.namespace] },
      ])
    })
  ]
  workspace_templates_placed_keys = [for t in local.workspace_templates_placed : "${t.namespace}/${t.name}"]

  workspace_ns_template_dangling = flatten([
    for ns, names in local.workspace_ns_template_requests : [
      for name in names : "${ns}/${name}" if !contains(keys(local.workspace_template_configs), name)
    ]
  ])
}

# ── In-use template guard ─────────────────────────────────────────────────────
# A WorkspaceTemplate referenced by a live Workspace cannot be deleted: the
# operator's template-protection finalizer holds it in Terminating. Read the live
# references each plan and refuse a render that would drop one.
#
# The list reads are per namespace (the provider lists one namespace at a time),
# over the listed namespaces plus "default", so unlisting "default" while in use
# is caught too, and the shared namespace: no template renders there, so a
# workspace still using one there refuses the plan (redeploy the template instead
# of upgrading it in place). A dropped created namespace is covered by the
# namespace guard below instead: deleting it would delete its workspaces.
#
# The reads must resolve at plan: a check left to apply runs after Terraform has already
# destroyed what it guards (an access point, a file system, an image repository), as
# Terraform orders a removal on no other node. A data source defers to apply while one
# of its depends_on has changes, so the reads depend on terraform_data.operator_installed,
# created once after the operator release and never changed: on the first deploy they
# defer to apply, after the operator installs the CRDs, and resolve at plan ever after.
# Never on workspace_defaults or the operator release, whose updates would defer every
# plan these guards protect. If the Workspace CRD is deleted out of band, every plan
# fails reading it (TROUBLESHOOT.md: replace both the release and this marker).
resource "terraform_data" "operator_installed" {
  depends_on = [helm_release.jupyter_k8s]
}

locals {
  workspace_guard_namespaces = toset(concat(local.workspace_ns_names, ["default", var.workspace_shared_namespace]))
}

data "kubernetes_resources" "live_workspaces" {
  for_each = local.workspace_guard_namespaces

  api_version = "workspace.jupyter.org/v1alpha1"
  kind        = "Workspace"
  namespace   = each.key

  depends_on = [terraform_data.operator_installed]
}

data "kubernetes_resources" "live_workspace_templates" {
  for_each = local.workspace_guard_namespaces

  api_version = "workspace.jupyter.org/v1alpha1"
  kind        = "WorkspaceTemplate"
  namespace   = each.key

  depends_on = [terraform_data.operator_installed]
}

# ── In-use namespace guard ────────────────────────────────────────────────────
# Dropping an entry deletes its namespace, cascading to every Workspace, PVC and
# EBS volume in it. Refuse while a dropped namespace still holds Workspaces.
#
# The dropped names come from a live read (the namespaces this deployment
# created, by label), so the Workspace reads cannot for_each over them: a
# deferred read (first deploy, operator upgrade) would make the keys unknown.
# A fixed count of reads is always known; each takes the i-th dropped name, or
# the shared namespace as an idle filler. A change dropping more namespaces than
# the count is refused outright.
locals {
  workspace_ns_drop_limit = 5
}

data "kubernetes_resources" "owned_workspace_namespaces" {
  api_version    = "v1"
  kind           = "Namespace"
  label_selector = "app.kubernetes.io/managed-by=jupyter-deploy,workspace.jupyter.org/workspaces-enabled=true"

  depends_on = [terraform_data.operator_installed]
}

locals {
  workspace_ns_dropped = sort([
    for n in data.kubernetes_resources.owned_workspace_namespaces.objects : n.metadata.name
    if !contains(local.workspace_ns_created, n.metadata.name)
  ])
}

data "kubernetes_resources" "dropped_namespace_workspaces" {
  count = local.workspace_ns_drop_limit

  api_version = "workspace.jupyter.org/v1alpha1"
  kind        = "Workspace"
  namespace   = try(local.workspace_ns_dropped[count.index], var.workspace_shared_namespace)

  depends_on = [terraform_data.operator_installed]
}

locals {
  # namespace => ["<ns>/<workspace>", ...], for the dropped namespaces only.
  workspace_ns_dropped_in_use = {
    for idx in range(min(length(local.workspace_ns_dropped), local.workspace_ns_drop_limit)) :
    local.workspace_ns_dropped[idx] => [
      for w in data.kubernetes_resources.dropped_namespace_workspaces[idx].objects : "${local.workspace_ns_dropped[idx]}/${w.metadata.name}"
    ]
    if length(data.kubernetes_resources.dropped_namespace_workspaces[idx].objects) > 0
  }
}

# ── Revoked team warning ──────────────────────────────────────────────────────
# Removing a team from a namespace revokes its RBAC there; the namespace's
# workspaces stay, but their owners in that team can no longer reach them.
# Advisory only: moving a team elsewhere is a legitimate change. Teams are read
# from the live RoleBinding the github-rbac chart renders in each namespace.
data "kubernetes_resources" "workspace_role_bindings" {
  for_each = toset(local.workspace_ns_names)

  api_version    = "rbac.authorization.k8s.io/v1"
  kind           = "RoleBinding"
  namespace      = each.key
  field_selector = "metadata.name=github-workspace-binding"

  depends_on = [terraform_data.operator_installed]
}

locals {
  # namespace => ["org:team", ...] granted live but absent from this change.
  # Subjects carry the chart's oidcGroupPrefix ("github:").
  workspace_ns_teams_revoked = {
    for ns, d in data.kubernetes_resources.workspace_role_bindings : ns => [
      for s in try(d.objects[0].subjects, []) : trimprefix(s.name, "github:")
      if !contains(local.workspace_ns_teams[ns], trimprefix(s.name, "github:"))
    ]
  }

  workspace_ns_teams_revoked_in_use = [
    for ns, teams in local.workspace_ns_teams_revoked : format(
      "%s from %s, which holds %s", join(", ", teams), ns,
      join(", ", [for w in data.kubernetes_resources.live_workspaces[ns].objects : "${ns}/${w.metadata.name}"])
    )
    if length(teams) > 0 && length(data.kubernetes_resources.live_workspaces[ns].objects) > 0
  ]
}

check "workspace_namespaces_revoked_teams" {
  assert {
    condition     = length(local.workspace_ns_teams_revoked_in_use) == 0
    error_message = "this change removes teams from namespaces with live workspaces; members of those teams lose access to the workspaces they own: ${join("; ", local.workspace_ns_teams_revoked_in_use)}."
  }
}

locals {
  # Only templates this release ships are guarded; hand-made ones are not ours to keep.
  workspace_templates_managed_keys = flatten([
    for ns, d in data.kubernetes_resources.live_workspace_templates : [
      for t in d.objects : "${t.metadata.namespace}/${t.metadata.name}"
      if try(t.metadata.annotations["meta.helm.sh/release-name"], "") == "workspace-defaults"
    ]
  ])

  # The labels the template-protection finalizer matches on.
  workspace_template_refs_live = [
    for w in flatten([for ns, d in data.kubernetes_resources.live_workspaces : d.objects]) : {
      workspace = "${w.metadata.namespace}/${w.metadata.name}"
      template  = "${try(w.metadata.labels["workspace.jupyter.org/template-namespace"], w.metadata.namespace)}/${try(w.metadata.labels["workspace.jupyter.org/template-name"], "")}"
    }
    if try(w.metadata.labels["workspace.jupyter.org/template-name"], "") != ""
  ]
  workspace_template_refs_guarded = [
    for r in local.workspace_template_refs_live : r if contains(local.workspace_templates_managed_keys, r.template)
  ]

  workspace_template_refs_dropped = {
    for r in local.workspace_template_refs_guarded : r.template => r.workspace...
    if !contains(local.workspace_templates_placed_keys, r.template)
  }
}

# ── Pinned sharing types warning ──────────────────────────────────────────────
# Every card pins its workspaces' access and ownership types, which the operator
# enforces when a workspace is created or updated, not on the ones already running.
# A workspace whose types differ from its template's pin (e.g. a Public workspace
# created from the jupyterlab card before the pin) keeps running, but the operator
# refuses to start it again. Advisory: the plan applies either way. A deployment
# holds hundreds of workspaces, so the warning counts them and names a few.
locals {
  workspace_sharing_examples = 3

  # "<ns>/<template>" => "<accessType>/<ownershipType>" the rendered card pins.
  workspace_template_sharing_pins = {
    for t in local.workspace_templates_placed : "${t.namespace}/${t.name}" => "${t.accessType}/${t.ownershipType}"
  }

  workspace_sharing_live = [
    for w in flatten([for ns, d in data.kubernetes_resources.live_workspaces : d.objects]) : {
      workspace = "${w.metadata.namespace}/${w.metadata.name}"
      template  = "${try(w.metadata.labels["workspace.jupyter.org/template-namespace"], w.metadata.namespace)}/${try(w.metadata.labels["workspace.jupyter.org/template-name"], "")}"
      # An unset type is what the operator's defaulter makes of it.
      types = "${coalesce(try(w.spec.accessType, ""), try(w.spec.ownershipType, ""), "Public")}/${coalesce(try(w.spec.ownershipType, ""), "Public")}"
    }
  ]

  workspace_sharing_mismatched = [
    for w in local.workspace_sharing_live :
    format("%s is %s on %s, which pins %s", w.workspace, w.types, w.template, local.workspace_template_sharing_pins[w.template])
    if lookup(local.workspace_template_sharing_pins, w.template, w.types) != w.types
  ]
  workspace_sharing_mismatched_more = length(local.workspace_sharing_mismatched) - min(length(local.workspace_sharing_mismatched), local.workspace_sharing_examples)
}

check "workspace_sharing_types_pinned" {
  assert {
    condition = length(local.workspace_sharing_mismatched) == 0
    error_message = format(
      "%d workspaces keep running, but the operator refuses to start them again: their access or ownership type differs from the one their card pins, e.g. %s%s. List them with: kubectl get workspaces -A -o custom-columns=NAMESPACE:.metadata.namespace,NAME:.metadata.name,TEMPLATE:.spec.templateRef.name,ACCESS:.spec.accessType,OWNERSHIP:.spec.ownershipType. As a cluster admin, make a workspace on a private card private: kubectl patch workspace <name> -n <namespace> --type merge -p '{\"spec\":{\"accessType\":\"OwnerOnly\",\"ownershipType\":\"OwnerOnly\"}}'; or recreate it from a shared card.",
      length(local.workspace_sharing_mismatched),
      join("; ", slice(local.workspace_sharing_mismatched, 0, min(length(local.workspace_sharing_mismatched), local.workspace_sharing_examples))),
      local.workspace_sharing_mismatched_more > 0 ? " (and ${local.workspace_sharing_mismatched_more} more)" : "",
    )
  }
}

# ── Pinned identity warning ───────────────────────────────────────────────────
# Cards resolve each workspace's uid (its owner's, or its namespace's on a shared card) on
# the pod security context, with the sysctl that keeps it off privileged ports, and give a
# user volume's card its init container. A workspace created before keeps the security
# contexts, volumes and init containers it was created with (the operator fills them only
# while empty): it keeps running without those protections, and its next start fails the
# pins until they are cleared. Its home files may keep uid 1000: group-writable, yet tools
# that check ownership (e.g. git's safe.directory) see another user.
locals {
  workspace_identity_unpinned = [
    for w in flatten([for ns, d in data.kubernetes_resources.live_workspaces : d.objects]) :
    "${w.metadata.namespace}/${w.metadata.name}"
    if tostring(try(w.spec.containerSecurityContext.runAsUser, "")) == "1000" || !contains(
      [for c in coalesce(try(w.spec.podSecurityContext.sysctls, null), []) : "${try(c.name, "")}=${try(c.value, "")}"],
      "net.ipv4.ip_unprivileged_port_start=1024",
    )
  ]
}

check "workspace_identity_pinned" {
  assert {
    condition = length(local.workspace_identity_unpinned) == 0
    error_message = format(
      "%d workspaces predate their card's security contexts, volumes or init container: they run without its protections, and the operator refuses to start them again, e.g. %s%s. As a cluster admin, clear them so the card's apply (a running workspace restarts): kubectl patch workspace <name> -n <namespace> --type merge -p '{\"spec\":{\"podSecurityContext\":null,\"containerSecurityContext\":null,\"volumes\":null,\"initContainers\":null}}'; or recreate them.",
      length(local.workspace_identity_unpinned),
      join(", ", slice(local.workspace_identity_unpinned, 0, min(length(local.workspace_identity_unpinned), local.workspace_sharing_examples))),
      length(local.workspace_identity_unpinned) > local.workspace_sharing_examples ? " (and ${length(local.workspace_identity_unpinned) - local.workspace_sharing_examples} more)" : "",
    )
  }
}

# What keeps workspace processes from being shared file-system clients themselves, in a
# release of its own so that the FSx file system, which trusts the uid a client asserts, is
# created after it (workspace_storage_fsx.tf): the workspace-egress NetworkPolicy of every
# workspace namespace (no file server port) and the admission policy refusing a workspace
# pod that may bind a port below 1024, all Lustre asks of a client.
resource "helm_release" "workspace_isolation" {
  name             = "workspace-isolation"
  chart            = "${path.module}/../charts/workspace-isolation"
  namespace        = local.release_namespaces.shared
  create_namespace = false

  # Every namespace a workspace pod may be found in (the FSx gate reads the same ones); the
  # admission policy covers workspace pods in any namespace.
  # The pod-ports policy denies only when an FSx file system exists: only Lustre trusts a
  # client's source port. Elsewhere it warns.
  set = concat(
    [
      for idx, ns in sort(tolist(local.workspace_guard_namespaces)) : {
        name  = "workspaceNamespaces[${idx}]"
        value = ns
      }
    ],
    [
      for idx, action in(local.workspace_fsx_enabled ? ["Deny"] : ["Warn", "Audit"]) : {
        name  = "podPortsValidationActions[${idx}]"
        value = action
      }
    ],
  )

  depends_on = [kubernetes_namespace_v1.shared, kubernetes_namespace_v1.workspaces]
}

resource "helm_release" "workspace_defaults" {
  name             = "workspace-defaults"
  chart            = "${path.module}/../charts/workspace-defaults"
  namespace        = local.release_namespaces.shared
  create_namespace = false
  # Ships the WorkspaceTemplates (operator-finalized). Install waits on
  # the operator reconciling them. Uninstall is ~seconds now that destroy_workspaces
  # clears the CRs first and the addon/node ordering keeps the operator alive, so
  # this 600s (vs 5-min default) is no longer strictly necessary.
  timeout = 600

  values = [
    yamlencode({
      workspaceTemplates = local.workspace_templates_placed
      sharedStorage      = local.workspace_storage_values
      networkPolicy = {
        routerPorts     = local.workspace_ingress_router_ports
        operatorPorts   = local.workspace_ingress_operator_ports
        routerPodLabels = local.workspace_ingress_router_pod_labels
      }
    })
  ]

  set = concat([
    {
      name  = "sharedNamespace"
      value = var.workspace_shared_namespace
    },
    {
      name  = "networkPolicy.routerNamespace"
      value = var.workspace_router_namespace
    },
    {
      name  = "networkPolicy.operatorNamespace"
      value = var.workspace_operator_namespace
    },
    ],
    # One workspace-ingress NetworkPolicy per namespace where workspaces run.
    [
      for idx, ns in local.workspace_ns_names : {
        name  = "networkPolicy.workspaceNamespaces[${idx}]"
        value = ns
      }
    ],
  )

  lifecycle {
    precondition {
      condition     = length(local.workspace_ns_dropped) <= local.workspace_ns_drop_limit
      error_message = "this change drops ${length(local.workspace_ns_dropped)} workspace namespaces (${join(", ", local.workspace_ns_dropped)}); drop at most ${local.workspace_ns_drop_limit} per change, so that each one is checked for live workspaces."
    }
    precondition {
      condition     = length(local.workspace_ns_dropped_in_use) == 0
      error_message = "removing a workspace namespace deletes its workspaces and their data: ${join("; ", [for ns, ws in local.workspace_ns_dropped_in_use : format("%s holds %s", ns, join(", ", ws))])}. Delete the workspaces first, or keep the entry."
    }
    precondition {
      condition = length(local.workspace_storage_claims_dropped_in_use) == 0
      error_message = format(
        "this change removes volumes, or the cards that bring them to a namespace, but %d workspaces still mount them, e.g. %s%s. A removed volume's files stay on the file system, and removing the last volume deletes the file system and every file on it. List them with: kubectl get workspaces -A -o custom-columns=NAMESPACE:.metadata.namespace,NAME:.metadata.name,CLAIMS:.spec.volumes[*].persistentVolumeClaimName. Copy what must survive elsewhere, then delete them: kubectl delete workspace <name> -n <namespace>.",
        length(local.workspace_storage_claims_dropped_in_use),
        join(", ", slice(local.workspace_storage_claims_dropped_in_use, 0, min(length(local.workspace_storage_claims_dropped_in_use), local.workspace_sharing_examples))),
        length(local.workspace_storage_claims_dropped_in_use) > local.workspace_sharing_examples ? " (and ${length(local.workspace_storage_claims_dropped_in_use) - local.workspace_sharing_examples} more)" : "",
      )
    }
    precondition {
      condition     = length(local.workspace_storage_sharing_changed) == 0
      error_message = "volumes keep their sharing mode for their lifetime (their claims pin an access point or directory): ${join(", ", local.workspace_storage_sharing_changed)}. Restore the mode, or declare a volume under a new name (it starts empty; the old volume's files stay on the file system)."
    }
    precondition {
      # A shared card runs as its namespace gid: it must never be the jd uid
      # (workspace_storage.tf), which owns what no member may.
      condition     = !contains([for ns, gid in local.workspace_ns_gids : tostring(gid)], tostring(local.workspace_jd_uid))
      error_message = "namespace gids must differ from ${local.workspace_jd_uid}, the uid the deployment reserves for itself: ${join(", ", [for ns, gid in local.workspace_ns_gids : ns if tostring(gid) == tostring(local.workspace_jd_uid)])}. Set another gid on its workspace_namespaces entry."
    }
    precondition {
      condition = length(local.workspace_storage_source_changed) == 0
      error_message = format(
        "volumes keep their file system, access point, directory or bucket for their lifetime (a claim's PersistentVolume pins its source), but this change moves %d claims, e.g. %s. Restore what moved them (e.g. a namespace's gid or a bucket_name), or declare the volume under a new name.",
        length(local.workspace_storage_source_changed),
        join(", ", slice(local.workspace_storage_source_changed, 0, min(length(local.workspace_storage_source_changed), local.workspace_sharing_examples))),
      )
    }
    precondition {
      condition     = length(local.workspace_template_refs_dropped) == 0
      error_message = "this change would delete workspace templates still used by live workspaces, which the operator holds in Terminating until those workspaces are deleted: ${join("; ", [for tmpl, ws in local.workspace_template_refs_dropped : format("%s used by %s", tmpl, join(", ", ws))])}. Keep offering the templates, or delete the workspaces first."
    }
    precondition {
      condition     = length(local.workspace_ns_template_dangling) == 0
      error_message = "workspace_namespaces templates must name workspace_templates cards: ${join(", ", local.workspace_ns_template_dangling)}."
    }
    precondition {
      condition     = contains(keys(local.workspace_template_bindings), local.workspace_default_card)
      error_message = "the default card ${local.workspace_default_card} must be listed in the templates key of a workspace_nodepools entry: every namespace offers it, and a workspace created without a card gets it."
    }
    precondition {
      condition     = length(local.workspace_card_volume_errors) == 0
      error_message = "workspace_templates volumes: ${join("; ", local.workspace_card_volume_errors)}."
    }
    precondition {
      condition     = length(local.workspace_template_dangling) == 0
      error_message = "workspace_nodepools templates reference configs missing from workspace_templates: ${join(", ", distinct(local.workspace_template_dangling))}."
    }
    precondition {
      condition     = alltrue([for name, b in local.workspace_template_bindings : length(b.roles) == 1])
      error_message = "a workspace_templates config referenced from pools with different roles cannot render one WorkspaceTemplate (a template pins one nodeSelector); define one config per role: ${join("; ", [for name, b in local.workspace_template_bindings : format("%s referenced with roles %s", name, join(",", b.roles)) if length(b.roles) > 1])}."
    }
    precondition {
      # A gpus config only schedules where a device is advertised; offered by
      # a plain pool, every workspace from that card stays Pending forever.
      condition = alltrue([
        for name, b in local.workspace_template_bindings :
        !contains(keys(b.config), "gpus") || b.accelerated
      ])
      error_message = "workspace_templates configs with gpus must be offered only by accelerator pools: ${join(", ", [for name, b in local.workspace_template_bindings : name if contains(keys(b.config), "gpus") && !b.accelerated])}."
    }
    precondition {
      # The default flows into every card without idle_minutes; variable validations
      # cannot reference other variables, so the window check sits here.
      condition     = var.workspaces_idle_shutdown_timeout_default >= var.workspaces_idle_shutdown_timeout_min && var.workspaces_idle_shutdown_timeout_default <= var.workspaces_idle_shutdown_timeout_max
      error_message = "workspaces_idle_shutdown_timeout_default (${var.workspaces_idle_shutdown_timeout_default}) must lie within the idle-shutdown window [${var.workspaces_idle_shutdown_timeout_min}, ${var.workspaces_idle_shutdown_timeout_max}]."
    }
    precondition {
      # A default outside the template's own override window would reject
      # every workspace from that card at creation time.
      condition = alltrue([
        for t in var.workspace_templates :
        tonumber(lookup(t, "idle_minutes", var.workspaces_idle_shutdown_timeout_default)) >= var.workspaces_idle_shutdown_timeout_min &&
        tonumber(lookup(t, "idle_minutes", var.workspaces_idle_shutdown_timeout_default)) <= var.workspaces_idle_shutdown_timeout_max
      ])
      error_message = "workspace_templates idle_minutes must lie within the idle-shutdown window [${var.workspaces_idle_shutdown_timeout_min}, ${var.workspaces_idle_shutdown_timeout_max}]."
    }
  }

  # The claims mount through the mount targets, under the file system policies, and the
  # FSx claims reach directories the scaffold Jobs create. The S3 claims mount with the
  # Mountpoint role's policy, on buckets that refuse requests without TLS.
  depends_on = [
    kubernetes_namespace_v1.shared, kubernetes_namespace_v1.workspaces, helm_release.workspace_router, helm_release.jupyter_k8s,
    module.workspace_efs, module.workspace_s3files, null_resource.workspace_fsx_scaffold_root,
    null_resource.workspace_fsx_scaffold_teams, aws_iam_role_policy_attachment.workspace_s3_mountpoint,
    module.s3_mountpoint_role, module.workspace_s3_owned_bucket,
  ]
}

# ── Orphan-CR detect + repair (GitHub issue #270) ────────────────────────────
#
# Replacing/uninstalling the operator release deletes the operator-owned CRDs,
# which cascade-deletes EVERY CR of those kinds — including the access-strategy
# and workspace-template owned by OTHER Helm releases. The Helm provider only
# diffs chart+values, not in-cluster objects, so the orphaned CR never triggers
# a planned change and `jd config`/`jd up` report "No changes" forever.
#
# Detect: list the live CR by name each plan. When it's gone the list is empty,
# the trigger value flips, and the null_resource is scheduled for replacement — so
# `jd config` surfaces the drift. A single-object kubernetes_resource read cannot do
# this: on a missing object the provider returns null and the plan fails.
# Repair: re-apply the CR from the owning release's rendered manifest.

locals {
  # The access strategies the router release owns, by the key the repair resources use.
  repaired_access_strategies = merge(
    { oauth = local.access_strategy_name },
    local.workspace_remote_access_enabled ? { websocket = local.remote_access_strategy_name } : {},
  )
}

data "kubernetes_resources" "access_strategy" {
  for_each = local.repaired_access_strategies

  api_version    = "workspace.jupyter.org/v1alpha1"
  kind           = "WorkspaceAccessStrategy"
  namespace      = var.workspace_shared_namespace
  field_selector = "metadata.name=${each.value}"

  depends_on = [helm_release.workspace_router, kubernetes_namespace_v1.shared]
}

resource "null_resource" "repair_access_strategy" {
  for_each = local.repaired_access_strategies

  triggers = {
    # Flips to "missing" when the CR is orphaned → forces replacement → repair runs.
    present = length(data.kubernetes_resources.access_strategy[each.key].objects) == 0 ? "missing" : "present"
    script = templatefile("${path.module}/local-repair-cr.sh.tftpl", {
      cluster_name      = local.cluster_name
      region            = var.region
      release_name      = "jupyter-k8s-aws-oidc"
      release_namespace = var.workspace_router_namespace
      cr_kind           = "WorkspaceAccessStrategy"
      cr_name           = each.value
      cr_namespace      = var.workspace_shared_namespace
    })
  }

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    quiet       = true
    command     = self.triggers.script
  }

  depends_on = [helm_release.workspace_router, kubernetes_namespace_v1.shared]
}

# Deployments from before the map hold the OAuth repair at the unkeyed address.
moved {
  from = null_resource.repair_access_strategy
  to   = null_resource.repair_access_strategy["oauth"]
}

data "kubernetes_resources" "workspace_template" {
  for_each = toset(local.workspace_templates_placed_keys)

  api_version    = "workspace.jupyter.org/v1alpha1"
  kind           = "WorkspaceTemplate"
  namespace      = split("/", each.key)[0]
  field_selector = "metadata.name=${split("/", each.key)[1]}"

  depends_on = [helm_release.workspace_defaults, kubernetes_namespace_v1.shared, kubernetes_namespace_v1.workspaces]
}

resource "null_resource" "repair_workspace_template" {
  for_each = toset(local.workspace_templates_placed_keys)

  triggers = {
    present = length(data.kubernetes_resources.workspace_template[each.key].objects) == 0 ? "missing" : "present"
    script = templatefile("${path.module}/local-repair-cr.sh.tftpl", {
      cluster_name      = local.cluster_name
      region            = var.region
      release_name      = "workspace-defaults"
      release_namespace = var.workspace_shared_namespace
      cr_kind           = "WorkspaceTemplate"
      cr_name           = split("/", each.key)[1]
      cr_namespace      = split("/", each.key)[0]
    })
  }

  provisioner "local-exec" {
    interpreter = ["/bin/bash", "-c"]
    quiet       = true
    command     = self.triggers.script
  }

  depends_on = [helm_release.workspace_defaults, kubernetes_namespace_v1.shared, kubernetes_namespace_v1.workspaces]
}
