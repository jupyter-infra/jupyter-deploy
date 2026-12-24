resource "random_password" "oauth2_proxy_cookie_secret" {
  length  = 32
  special = false
}

resource "random_password" "dex_client_secret" {
  length  = 32
  special = false
}

locals {
  traefik_crds_repo   = "https://traefik.github.io/charts"
  enable_external_dns = true

  oauth_teams_parsed = [
    for entry in var.oauth_allowed_teams : {
      org  = split(":", entry)[0]
      team = split(":", entry)[1]
    }
  ]
  github_orgs_unique = distinct([for t in local.oauth_teams_parsed : t.org])

  # Every namespace a template release installs into. Each helm_release takes its
  # namespace from here (tests/unit enforces it), so workspace_namespaces can refuse
  # all of them (workspaces.tf), including namespaces later components add.
  release_namespaces = {
    kube_system = "kube-system"
    karpenter   = "karpenter"
    keda        = "keda"
    monitoring  = "monitoring"
    operator    = var.workspace_operator_namespace
    router      = var.workspace_router_namespace
    shared      = var.workspace_shared_namespace
    # The Mountpoint for S3 add-on runs its Mountpoint pods there (eks_addons.tf).
    mount_s3 = "mount-s3"
  }
}

# Shared namespace where workspace-layer resources live (WorkspaceTemplate,
# AccessStrategy, RBAC RoleBindings). Lives here in the platform layer because the
# operator/router charts and the workspaces.tf resources all sit on top of it; on
# destroy it must outlive every release that ships objects into it (those releases
# depend_on it, so it is torn down after them).
resource "kubernetes_namespace_v1" "shared" {
  metadata {
    name = var.workspace_shared_namespace
    labels = {
      "app.kubernetes.io/managed-by" = "jupyter-deploy"
    }
  }

  depends_on = [aws_eks_access_policy_association.admin_role, aws_eks_access_policy_association.admin_user, aws_eks_node_group.platform, helm_release.karpenter]
}

resource "helm_release" "traefik_crds" {
  name             = "traefik-crds"
  repository       = local.traefik_crds_repo
  chart            = "traefik-crds"
  version          = var.traefik_crd_chart_version
  namespace        = local.release_namespaces.router
  create_namespace = true

  # Access policy associations must outlive all K8s resources — without them the
  # K8s/Helm provider loses authorization and destroy operations fail with "forbidden".
  #
  # aws_eks_node_group.platform: EVERY resource in this platform layer depends on the node
  # groups (see also kubernetes_namespace_v1.shared / jupyter_k8s / workspace_router).
  # On create this guarantees nodes exist before anything schedules pods; on destroy
  # (reverse order) it keeps the node groups — and the operator scheduled on them —
  # alive until every release has finished uninstalling. Without it the node groups
  # and helm uninstalls tear down concurrently; the operator dies mid-uninstall and
  # CR finalizers never clear → "context deadline exceeded" (run 28182357633).
  depends_on = [null_resource.platform, aws_eks_access_policy_association.admin_role, aws_eks_access_policy_association.admin_user, aws_eks_node_group.platform]
}

resource "helm_release" "jupyter_k8s" {
  name             = "jupyter-k8s"
  chart            = var.workspace_operator_chart_oci
  version          = var.workspace_operator_chart_version
  namespace        = local.release_namespaces.operator
  create_namespace = true

  set = concat(
    [
      {
        name  = "certManager.enable"
        value = "true"
      },
      {
        name  = "crd.enable"
        value = "true"
      },
      {
        name  = "workspaceTemplates.defaultNamespace"
        value = var.workspace_shared_namespace
      },
      {
        name  = "manager.nodeSelector.jupyter-deploy/role"
        value = "platform"
      },
    ],
    # Remote access (workspace_remote_access.tf): the operator signs the connection
    # tokens of the WebSocket access strategy with a rotated in-cluster secret.
    local.workspace_remote_access_enabled ? [
      {
        name  = "extensionApi.jwtSecret.enable"
        value = "true"
      },
    ] : [],
  )

  lifecycle {
    precondition {
      condition     = module.operator_chart_floor_template_policies.at_floor
      error_message = "the workspace templates need the jupyter-k8s chart at 0.5.1 or later, which enforces the sharing types, security contexts and volumes they pin and resolves the user volumes' directories (subPath templates); workspace_operator_chart_version is \"${var.workspace_operator_chart_version}\"."
    }
    precondition {
      condition     = !local.workspace_remote_access_enabled || local.remote_access_chart_at_floor.operator
      error_message = "a VS Code or Kiro Crew card (app = \"vscode\" or \"kirocrew\") needs the jupyter-k8s chart at 0.3.0 or later, which serves workspace connections and signs their tokens; workspace_operator_chart_version is \"${var.workspace_operator_chart_version}\"."
    }
  }

  depends_on = [null_resource.platform, helm_release.traefik_crds, kubernetes_namespace_v1.shared, aws_eks_node_group.platform]
}

resource "helm_release" "workspace_router" {
  name             = "jupyter-k8s-aws-oidc"
  chart            = var.workspace_router_chart_oci
  version          = var.workspace_router_chart_version
  namespace        = local.release_namespaces.router
  create_namespace = true
  wait             = false
  timeout          = 600

  # Tags the NLB, its target groups and its security group (via the Service's
  # aws-load-balancer-additional-resource-tags annotation) so the DeploymentId tag
  # sweep finds them. Applied when the NLB is created only: the in-tree controller
  # never re-tags an existing one.
  #
  # The ebs-sc tags select the workspace volumes to snapshot (workspace_snapshots.tf).
  values = [
    yamlencode({
      traefik      = { additionalResourceTags = local.combined_tags }
      storageClass = { ebs = { additionalResourceTags = local.workspace_volume_tags } }
    })
  ]

  set = concat(
    [
      {
        name  = "domain"
        value = local.full_domain
      },
      # Public TLS terminates at the NLB with this ACM certificate; the NLB then
      # re-encrypts to Traefik, which serves a certificate from the private CA the
      # chart mints. Read through aws_acm_certificate_validation (not the certificate
      # resource) so the release is ordered after ACM has actually issued it — a
      # PENDING_VALIDATION certificate cannot be attached to a listener.
      {
        name  = "tls.acm.certificateArn"
        value = aws_acm_certificate_validation.public.certificate_arn
      },
      # NLB targets are node instances on the Service NodePort, not pods, so without
      # this EVERY node joins the target group — including workspace nodes that never
      # run Traefik, which then forward each request through kube-proxy (and possibly
      # across AZs). The value MUST match the effective Traefik node selector below,
      # or the chart refuses to render.
      {
        name  = "traefik.targetNodeLabels.jupyter-deploy/role"
        value = "routing"
      },
      {
        name  = "github.clientId"
        value = var.oauth_app_client_id
      },
      {
        name  = "externalDns.enabled"
        value = tostring(local.enable_external_dns)
      },
      {
        name  = "storageClass.ebs.create"
        value = "true"
      },
      # Mark ebs-sc the cluster default StorageClass so PVCs with no explicit
      # storageClassName bind; e.g. a no-template Workspace, which sends storage
      # without a class (#321). Template-backed workspaces set the class
      # explicitly and are unaffected.
      {
        name  = "storageClass.ebs.isDefault"
        value = "true"
      },
      {
        name  = "storageClass.efs.create"
        value = "false"
      },
      {
        name  = "nodeSelector.jupyter-deploy/role"
        value = "routing"
      },
      # The routing Karpenter NodePool carries a NoSchedule taint. The aws-oidc
      # chart no longer ships a default toleration (it is topology-neutral), so
      # inject the matching toleration here or routing pods stay Pending.
      {
        name  = "tolerations[0].key"
        value = "jupyter-deploy/role"
      },
      {
        name  = "tolerations[0].operator"
        value = "Equal"
      },
      {
        name  = "tolerations[0].value"
        value = "routing"
      },
      {
        name  = "tolerations[0].effect"
        value = "NoSchedule"
      },
      # KEDA autoscaling for the routing tier. The aws-oidc chart defaults these
      # to false (it carries no hard dependency on the KEDA operator/CRDs or
      # Prometheus); jupyter-deploy provisions KEDA + Prometheus, so enable here.
      {
        name  = "traefik.keda.enabled"
        value = "true"
      },
      {
        name  = "authmiddleware.keda.enabled"
        value = "true"
      },
      {
        name  = "webApp.keda.enabled"
        value = "true"
      },
    ],
    # Dex GitHub connector: controls which org/team members can authenticate via OIDC.
    # Separate from RBAC — see helm_release.github_rbac for K8s authorization.
    [
      for idx, org in local.github_orgs_unique : {
        name  = "github.orgs[${idx}].name"
        value = org
      }
    ],
    flatten([
      for org_index, org in local.github_orgs_unique : [
        for team_index, t in [for t in local.oauth_teams_parsed : t.team if t.org == org] : {
          name  = "github.orgs[${org_index}].teams[${team_index}]"
          value = t
        }
      ]
    ]),
    [
      {
        name  = "accessStrategy.createOAuth"
        value = "true"
      },
      {
        name  = "accessStrategy.namespace"
        value = var.workspace_shared_namespace
      },
      {
        name  = "accessStrategy.createNamespace"
        value = "false"
      },
      # Workspace ingress NetworkPolicy is owned by the workspace-defaults chart
      # (namespace-scoped), not created per-workspace by the router chart.
      {
        name  = "accessStrategy.createNetworkPolicy"
        value = "false"
      },
      {
        name  = "githubRbac.create"
        value = "false"
      },
    ],
    # Remote access (workspace_remote_access.tf): the WebSocket access strategy with
    # its sidecar, and the bearer-auth handler that verifies the connection tokens.
    local.workspace_remote_access_enabled ? [
      {
        name  = "accessStrategy.createWebSocket"
        value = "true"
      },
      {
        name  = "authmiddleware.enableBearerAuth"
        value = "true"
      },
      # The sidecar copy (applications.tf), split the way the chart joins its three image
      # values, repository/imageName:imageTag.
      {
        name  = "accessStrategy.webSocket.image.repository"
        value = module.app_ws_proxy[0].registry
      },
      {
        name  = "accessStrategy.webSocket.image.imageName"
        value = module.app_ws_proxy[0].repository_name
      },
      {
        name  = "accessStrategy.webSocket.image.imageTag"
        value = module.app_ws_proxy[0].image_tag
      },
      # The ports the NetworkPolicy admits and the readiness probe connects to.
      {
        name  = "accessStrategy.webSocket.port"
        value = tostring(local.remote_access_sidecar_port)
      },
      {
        name  = "accessStrategy.webSocket.targetPort"
        value = tostring(local.remote_access_ssh_port)
      },
    ] : [],
    # Workspace namespaces the web app offers: the default one, plus the rest of
    # workspace_namespaces (also discovered by their workspaces-enabled label).
    [
      {
        name  = "webApp.workspacesDefaultNamespace"
        value = local.workspace_ns_names[0]
      },
    ],
    [
      for idx, ns in slice(local.workspace_ns_names, 1, length(local.workspace_ns_names)) : {
        name  = "webApp.workspaceNamespaceSelection.additionalNamespaces[${idx}]"
        value = ns
      }
    ],
    # Kubectl access page: cluster details injected from EKS module outputs
    [
      {
        name  = "webApp.clusterAccess.clusterName"
        value = module.eks_cluster.cluster_name
      },
      {
        name  = "webApp.clusterAccess.apiServer"
        value = module.eks_cluster.cluster_endpoint
      },
      {
        name  = "webApp.clusterAccess.caCertBase64"
        value = module.eks_cluster.cluster_ca_certificate
      },
    ],
  )

  set_sensitive = [
    {
      name  = "github.clientSecret"
      value = var.oauth_app_client_secret
    },
    {
      name  = "oauth2Proxy.cookieSecret"
      value = base64encode(random_password.oauth2_proxy_cookie_secret.result)
    },
    {
      name  = "dex.oauth2ProxyClientSecret"
      value = random_password.dex_client_secret.result
    },
  ]

  lifecycle {
    precondition {
      condition = length(local.workspace_remote_access_dropped_in_use) == 0
      error_message = format(
        "this change removes the last VS Code or Kiro Crew card (app = \"vscode\" or \"kirocrew\"), which removes the VS Code images and the WebSocket access strategy, but %d workspaces still connect through it, e.g. %s%s. List them with: kubectl get workspaces -A -o custom-columns=NAMESPACE:.metadata.namespace,NAME:.metadata.name,STRATEGY:.spec.accessStrategy.name. Delete them first (kubectl delete workspace <name> -n <namespace>), or keep such a card.",
        length(local.workspace_remote_access_dropped_in_use),
        join(", ", slice(local.workspace_remote_access_dropped_in_use, 0, min(length(local.workspace_remote_access_dropped_in_use), local.workspace_sharing_examples))),
        length(local.workspace_remote_access_dropped_in_use) > local.workspace_sharing_examples ? " (and ${length(local.workspace_remote_access_dropped_in_use) - local.workspace_sharing_examples} more)" : "",
      )
    }
    precondition {
      condition     = !local.workspace_remote_access_enabled || local.remote_access_chart_at_floor.router
      error_message = "a VS Code or Kiro Crew card (app = \"vscode\" or \"kirocrew\") needs the aws-oidc chart at 0.2.1 or later, which carries the WebSocket access strategy; workspace_router_chart_version is \"${var.workspace_router_chart_version}\"."
    }
  }

  depends_on = [null_resource.platform, helm_release.jupyter_k8s, helm_release.traefik_crds, null_resource.wait_for_lb_cleanup, kubernetes_namespace_v1.shared, null_resource.sync_ebs_storage_class]
}
