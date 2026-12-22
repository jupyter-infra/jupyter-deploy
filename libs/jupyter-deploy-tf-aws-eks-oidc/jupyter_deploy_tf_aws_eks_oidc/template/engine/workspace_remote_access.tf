# Remote access (jupyter-k8s#509): the workspace side of SSH over the HTTPS ingress and
# the VS Code and Kiro Crew card values that workspaces.tf places. helm.tf turns on the
# WebSocket access strategy, the token signing and its verification; workspaces.tf repairs
# the strategy when an operator upgrade orphans it.
locals {
  # One build of jupyter-infra/workspace-websocket-proxy (v0.1.0-rc.2) publishes the sidecar
  # image and the SSH server image, both pinned here by the digest of the tag's image index so
  # a re-pushed tag changes nothing a workspace pod runs. The VS Code image copies the SSH server
  # in (applications/vscode); applications.tf copies the sidecar into its own ECR repository.
  remote_access_proxy_image   = "ghcr.io/jupyter-infra/workspace-websocket-proxy@sha256:ba0ce13cb958cbc63cb25e2ea9fafb805c76cb0daecd24fece07bea08ee5feda"
  remote_access_server_image  = "ghcr.io/jupyter-infra/remote-access-server@sha256:2041e8de768bf925cd4d5962fb1cdccbbb1db1cb457b2e522b279389c14337c7"
  remote_access_strategy_name = "websocket-access-strategy"

  # The sidecar's listen port, accessStrategy.webSocket.port in the aws-oidc chart.
  remote_access_sidecar_port = 8080
  # The SSH server's loopback port: the image's entrypoint runs it there and the chart's
  # accessStrategy.webSocket.targetPort defaults to it.
  remote_access_ssh_port = 2222

  vscode_app = {
    displayName    = "VS Code"
    description    = "Workspace for VS Code, Cursor or Kiro over SSH, with persistent EBS storage"
    imageUri       = one(module.app_vscode[*].image_uri)
    appType        = "vscode"
    accessStrategy = local.remote_access_strategy_name
    # The editor's remote server needs about 2Gi; a smaller limit gets it OOM-killed
    # on the first heavy extension.
    defaultResources = {
      requests = { cpu = "500m", memory = "2Gi" }
      limits   = { cpu = "2", memory = "4Gi" }
    }
    resourceBounds = {
      cpu    = { min = "100m", max = "8" }
      memory = { min = "2Gi", max = "32Gi" }
    }
    # The SSH server binds the pod's loopback interface, which the kubelet's TCP probe
    # cannot reach from the node, so the probe connects from inside the container.
    readinessProbe = {
      command             = ["bash", "-c", "exec 3<>/dev/tcp/127.0.0.1/${local.remote_access_ssh_port}"]
      initialDelaySeconds = 2
      periodSeconds       = 3
      failureThreshold    = 30
    }
    # Nothing in the pod reports editor activity yet, so the card carries no idle policy.
    idleDetection = null
    # The image's entrypoint: the SSH server alone.
    containerConfig = null
  }

  # A Kiro Crew card is the VS Code card with a Kiro Crew gateway beside the SSH server: the
  # same image, started with tini and the script that keeps the gateway running
  # (applications/vscode/kirocrew-start.py). The gateway listens on the pod's loopback
  # interface and the desktop app reaches it through an SSH port forward, so the card adds no
  # port, Service or route to the VS Code one.
  kirocrew_app = merge(local.vscode_app, {
    displayName = "Kiro Crew"
    description = "Workspace for the Kiro Crew desktop app over SSH, with persistent EBS storage"
    appType     = "kirocrew"
    # The gateway alone holds about 1.5Gi.
    defaultResources = {
      requests = { cpu = "1", memory = "4Gi" }
      limits   = { cpu = "4", memory = "8Gi" }
    }
    resourceBounds = {
      cpu    = local.vscode_app.resourceBounds.cpu
      memory = { min = "4Gi", max = "32Gi" }
    }
    containerConfig = {
      command = [
        "/usr/bin/tini", "--", "/usr/local/bin/workspace-entrypoint.sh", "/usr/local/bin/kirocrew-start.py",
        "/usr/local/bin/remote-access-server", "--port", tostring(local.remote_access_ssh_port),
      ]
    }
  })
}

# The chart versions remote access needs: the aws-oidc chart carries the WebSocket
# strategy from 0.2.1, the jupyter-k8s chart the WebSocket connection type from 0.3.0.
# helm.tf checks the results in the releases' preconditions.
module "router_chart_floor" {
  source        = "./modules/chart_floor"
  chart_version = var.workspace_router_chart_version
  floor         = [0, 2, 1]
}

module "operator_chart_floor" {
  source        = "./modules/chart_floor"
  chart_version = var.workspace_operator_chart_version
  floor         = [0, 3, 0]
}

locals {
  remote_access_chart_at_floor = {
    router   = module.router_chart_floor.at_floor
    operator = module.operator_chart_floor.at_floor
  }
}

# ── Remote access teardown guard ──────────────────────────────────────────────
# Removing the last card with app = "vscode" or "kirocrew" removes the WebSocket strategy,
# the token signing and both images. Refuse while a workspace connects through the strategy
# (precondition on helm_release.workspace_router; the reads resolve at plan, workspaces.tf).
locals {
  # Workspaces connecting through the WebSocket strategy, while this change removes it.
  workspace_remote_access_dropped_in_use = local.workspace_remote_access_enabled ? [] : [
    for w in flatten([for ns, d in data.kubernetes_resources.live_workspaces : d.objects]) :
    "${w.metadata.namespace}/${w.metadata.name}"
    if try(w.spec.accessStrategy.name, "") == local.remote_access_strategy_name
  ]
}

