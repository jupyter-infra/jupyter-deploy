cluster_name_prefix              = "jupyter-deploy-eks"
region                           = "us-west-2"
kubernetes_version               = "1.37"
workspace_namespaces             = []
admin_role_names                 = []
admin_user_names                 = []
cluster_log_retention_days       = 30
custom_tags                      = {}
workspace_operator_namespace     = "jupyter-k8s-system"
workspace_router_namespace       = "jupyter-k8s-router"
workspace_shared_namespace       = "jupyter-k8s-shared"
workspace_operator_chart_oci     = "oci://ghcr.io/jupyter-infra/charts/jupyter-k8s"
workspace_operator_chart_version = "0.5.1"
workspace_router_chart_oci       = "oci://ghcr.io/jupyter-infra/charts/jupyter-k8s-aws-oidc"
workspace_router_chart_version   = "0.3.4"
traefik_crd_chart_version        = "1.15.0"

cluster_autoscaler_chart_version = "9.61.0"

enable_component_logging     = true
component_log_retention_days = 7
fluentbit_chart_version      = "0.2.1"

workspaces_idle_shutdown_enabled            = true
workspaces_idle_shutdown_timeout_default    = 60
workspaces_idle_shutdown_timeout_min        = 15
workspaces_idle_shutdown_timeout_max        = 480
workspace_app_jupyterlab_use                = true
workspace_app_jupyterlab_app_type           = "jupyterlab"
workspace_app_jupyterlab_image_name         = "jupyterlab-v0.5.1"
workspace_app_jupyterlab_image_build        = "v1"
workspace_app_claude_code_version           = "2.1.355"
workspace_app_codex_version                 = "0.179.0"
workspace_app_vscode_image_name             = "vscode-v0.5.1"
workspace_app_vscode_image_build            = "v1"
workspace_app_ws_proxy_image_name           = "ws-proxy-v0.5.1"
workspace_app_ws_proxy_image_build          = "v1"
workspace_bedrock_enabled                   = true
workspace_bedrock_inference_scope           = "geo"
workspace_bedrock_model_patterns            = ["anthropic.claude-*", "openai.gpt-*"]
workspace_bedrock_codex_model_probe_enabled = true
workspace_volume_snapshots_enabled          = true
workspace_volume_snapshot_interval_hours    = 24
workspace_volume_snapshot_retain_count      = 7

workspace_shared_storage_termination_protection = "enabled"

platform_instance_types = ["m5.large"]
platform_disk_size_gb   = 50
platform_min_size       = 2
platform_max_size       = 3

karpenter_version  = "1.15.5"
keda_version       = "2.21.2"
prometheus_version = "31.3.1"

routing_max_cpu    = "32"
routing_max_memory = "128Gi"

node_expire_after = "504h"

routing_instance_categories     = ["c", "m"]
routing_instance_generation_min = "6"
routing_disk_size_gb            = 50

# The flags pick the pools by alias: the cpu pool takes the cards of
# enable_shared_workspaces, enable_default_vscode_app and enable_default_kirocrew_app; the
# gpu pool is deployed only with enable_default_gpu_pool, and takes its cards. Its role is
# explicit: the accelerator default would yield "workspace-gpu" (the pool name), and tests,
# fixtures and docs pin "workspaces-gpu".
workspace_nodepools = [
  {
    name              = "workspace-cpu"
    alias             = "cpu"
    instance_families = "c6i,m6i,r6i,c7i,m7i,r7i"
    disk_size_gb      = "50"
    max_cpu           = "512"
    max_memory        = "2048Gi"
    templates         = "jupyterlab"
  },
  {
    name              = "workspace-gpu"
    alias             = "gpu"
    instance_families = "g4dn,g5,g6,g6e,g7,g7e"
    disk_size_gb      = "100"
    max_cpu           = "64"
    max_memory        = "256Gi"
    max_gpus          = "4"
    accelerator       = "nvidia"
    role              = "workspaces-gpu"
  }
]

# Cards no pool lists are dormant. The flags list the cards by alias:
# enable_shared_workspaces, enable_default_vscode_app and enable_default_kirocrew_app list
# jupyterlab-shared, vscode and kirocrew on the cpu pool; enable_default_gpu_pool lists
# jupyterlab-gpu on the gpu pool, plus jupyterlab-gpu-shared with enable_shared_workspaces
# and vscode-gpu with enable_default_vscode_app.
workspace_templates = [
  {
    name         = "jupyterlab"
    alias        = "jupyterlab"
    display_name = "JupyterLab"
    description  = "JupyterLab workspace with persistent EBS storage"
  },
  {
    name         = "jupyterlab-shared"
    alias        = "jupyterlab-shared"
    access       = "shared"
    display_name = "JupyterLab (shared)"
    description  = "Shared JupyterLab workspace that every member of the namespace can open, with persistent EBS storage"
  },
  {
    name         = "vscode"
    alias        = "vscode"
    app          = "vscode"
    display_name = "VS Code"
    description  = "Workspace for VS Code, Cursor or Kiro over SSH, with persistent EBS storage"
  },
  {
    name         = "kirocrew"
    alias        = "kirocrew"
    app          = "kirocrew"
    display_name = "Kiro Crew"
    description  = "Workspace for the Kiro Crew desktop app over SSH, with persistent EBS storage"
  },
  {
    name         = "jupyterlab-gpu"
    alias        = "jupyterlab-gpu"
    display_name = "JupyterLab GPU"
    description  = "JupyterLab workspace with one NVIDIA GPU and persistent EBS storage"
    gpus         = "1"
    cpu          = "3"
    memory       = "12Gi"
  },
  {
    name         = "jupyterlab-gpu-shared"
    alias        = "jupyterlab-gpu-shared"
    access       = "shared"
    display_name = "JupyterLab GPU (shared)"
    description  = "Shared JupyterLab workspace with one NVIDIA GPU that every member of the namespace can open, with persistent EBS storage"
    gpus         = "1"
    cpu          = "3"
    memory       = "12Gi"
  },
  {
    name         = "vscode-gpu"
    alias        = "vscode-gpu"
    app          = "vscode"
    display_name = "VS Code GPU"
    description  = "Workspace for VS Code, Cursor or Kiro over SSH, with one NVIDIA GPU and persistent EBS storage"
    gpus         = "1"
    cpu          = "3"
    memory       = "12Gi"
  },
]
workspace_volumes_efs                          = []
workspace_volumes_s3files                      = []
workspace_volumes_fsx                          = []
workspace_storage_fsx_size_gib                 = 1200
workspace_storage_fsx_throughput_mibps_per_tib = 125
workspace_volumes_s3_owned                     = []
workspace_volumes_s3_external                  = []
enable_default_gpu_pool                        = false
enable_shared_workspaces                       = true
enable_default_vscode_app                      = false
enable_default_kirocrew_app                    = false
nvidia_device_plugin_version                   = "0.20.2"
