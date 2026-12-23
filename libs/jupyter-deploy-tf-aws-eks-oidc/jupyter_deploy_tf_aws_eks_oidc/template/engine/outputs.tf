output "cluster_name" {
  description = "Name of the EKS cluster."
  value       = module.eks_cluster.cluster_name
}

output "cluster_endpoint" {
  description = "API server endpoint URL for the EKS cluster."
  value       = module.eks_cluster.cluster_endpoint
}

output "platform_mng_names" {
  description = "Names of the EKS managed node groups."
  # tolist() coerces the bracket literal from tuple(string) to list(string); a bare
  # [ ... ] literal is typed as a tuple, which the jd output parser doesn't recognize.
  value = tolist([aws_eks_node_group.platform.node_group_name])
}

output "cluster_arn" {
  description = "ARN of the EKS cluster."
  value       = module.eks_cluster.cluster_arn
}

output "cluster_ca_certificate" {
  description = "Base64-encoded CA certificate for the EKS cluster."
  value       = module.eks_cluster.cluster_ca_certificate
  sensitive   = true
}

output "region" {
  description = "AWS region where the cluster is deployed."
  value       = data.aws_region.current.id
}

output "deployment_id" {
  description = "Unique deployment identifier (random hex suffix)."
  value       = random_id.postfix.hex
}

output "vpc_id" {
  description = "ID of the VPC hosting the EKS cluster."
  value       = module.vpc.vpc_id
}

output "workspace_operator_namespace" {
  description = "Kubernetes namespace for the workspace operator controller."
  value       = var.workspace_operator_namespace
}

output "workspace_router_namespace" {
  description = "Kubernetes namespace for routing components (traefik, dex, oauth2-proxy)."
  value       = var.workspace_router_namespace
}

output "workspace_shared_namespace" {
  description = "Kubernetes namespace for shared workspace resources."
  value       = var.workspace_shared_namespace
}

output "kube_system_namespace" {
  description = "The kube-system namespace, where core add-on DaemonSets (vpc-cni, kube-proxy) run."
  value       = local.release_namespaces.kube_system
}

output "karpenter_namespace" {
  description = "Kubernetes namespace for the Karpenter controller and NodePool resources."
  value       = local.release_namespaces.karpenter
}

output "keda_namespace" {
  description = "Kubernetes namespace for the KEDA operator."
  value       = local.release_namespaces.keda
}

output "monitoring_namespace" {
  description = "Kubernetes namespace for Prometheus and monitoring components."
  value       = local.release_namespaces.monitoring
}

output "workspace_base_url" {
  description = "Base URL for workspace access."
  value       = local.workspaces_base_url
}

output "get_started_url" {
  description = "URL to the web UI."
  value       = "https://${local.full_domain}/"
}

output "secret_arn" {
  description = "ARN of the Secrets Manager secret storing the OAuth app client secret."
  value       = module.oauth_secret.secret_arn
}

output "jupyterlab_image_uri" {
  description = "ECR image URI for the JupyterLab workspace image."
  value       = var.workspace_app_jupyterlab_use ? module.app_jupyterlab[0].image_uri : ""
}

output "jupyterlab_ecr_repository_name" {
  description = "ECR repository name for the JupyterLab workspace image."
  value       = try(module.app_jupyterlab[0].repository_name, "")
}

output "jupyterlab_image_tag" {
  description = "Current image tag for the JupyterLab workspace image."
  value       = try(module.app_jupyterlab[0].image_tag, "")
}

output "vscode_image_uri" {
  description = "ECR image URI for the VS Code workspace image; empty unless a workspace_templates card has app = \"vscode\" or \"kirocrew\"."
  value       = try(module.app_vscode[0].image_uri, "")
}

output "vscode_ecr_repository_name" {
  description = "ECR repository name for the VS Code workspace image; empty unless a workspace_templates card has app = \"vscode\" or \"kirocrew\"."
  value       = try(module.app_vscode[0].repository_name, "")
}

output "vscode_image_tag" {
  description = "Current image tag for the VS Code workspace image; empty unless a workspace_templates card has app = \"vscode\" or \"kirocrew\"."
  value       = try(module.app_vscode[0].image_tag, "")
}

output "ws_proxy_image_uri" {
  description = "ECR image URI of the ws-proxy sidecar copy run by VS Code and Kiro Crew workspace pods; empty unless a workspace_templates card has app = \"vscode\" or \"kirocrew\"."
  value       = try(module.app_ws_proxy[0].image_uri, "")
}

output "ws_proxy_ecr_repository_name" {
  description = "ECR repository name for the ws-proxy sidecar copy; empty unless a workspace_templates card has app = \"vscode\" or \"kirocrew\"."
  value       = try(module.app_ws_proxy[0].repository_name, "")
}

output "ws_proxy_image_tag" {
  description = "Current image tag for the ws-proxy sidecar copy; empty unless a workspace_templates card has app = \"vscode\" or \"kirocrew\"."
  value       = try(module.app_ws_proxy[0].image_tag, "")
}

output "kubeconfig_path" {
  description = "Path to the local kubeconfig file for this cluster."
  value       = abspath("${path.root}/.kube/config")
}

output "workspace_crd_group" {
  description = "API group for the Workspace custom resource."
  value       = "workspace.jupyter.org"
}

output "workspace_crd_version" {
  description = "API version for the Workspace custom resource."
  value       = "v1alpha1"
}

output "workspace_crd_plural" {
  description = "Plural name for the Workspace custom resource."
  value       = "workspaces"
}

output "workspace_patch_start" {
  description = "JSON patch body to start a workspace."
  value       = "{\"spec\":{\"desiredStatus\":\"Running\"}}"
}

output "workspace_patch_stop" {
  description = "JSON patch body to stop a workspace."
  value       = "{\"spec\":{\"desiredStatus\":\"Stopped\"}}"
}

output "server_default_scope" {
  description = "Default Kubernetes namespace for workspace resources."
  value       = local.workspace_ns_names[0]
}

output "component_template_scope" {
  description = "Kubernetes namespace where `jd component` and `jd health` read the jupyterlab WorkspaceTemplate: default when it is a workspace namespace, else the first one."
  value       = contains(local.workspace_ns_names, "default") ? "default" : local.workspace_ns_names[0]
}

output "workspace_bedrock_roles" {
  description = "JSON-encoded map of workspace namespace to the IAM role ARN granting its workspaces Bedrock; namespaces without Bedrock are absent."
  value       = jsonencode({ for ns in local.workspace_bedrock_namespaces : ns => module.workspace_bedrock_role[ns].role_arn })
}

output "acm_certificate_arn" {
  description = "ARN of the ACM certificate for the deployment domain."
  # Read through the validation resource, not the certificate: this way anything
  # consuming the ARN is ordered after ACM has actually issued it.
  value = aws_acm_certificate_validation.public.certificate_arn
}

output "load_balancer_tags" {
  description = "JSON-encoded tags used to look up the ingress load balancer via Resource Groups Tagging API."
  value = jsonencode({
    "kubernetes.io/cluster/${module.eks_cluster.cluster_name}" = "owned"
    "kubernetes.io/service-name"                               = "${var.workspace_router_namespace}/traefik"
  })
}


output "workspace_efs_file_system_id" {
  description = "ID of the EFS file system holding the workspace_volumes_efs volumes; empty when the list is empty."
  value       = try(module.workspace_efs[0].id, "")
}

output "workspace_s3files_file_system_id" {
  description = "ID of the S3 Files file system holding the workspace_volumes_s3files volumes; empty when the list is empty."
  value       = try(module.workspace_s3files[0].id, "")
}

output "workspace_s3files_bucket_name" {
  description = "Name of the bucket behind the S3 Files file system; empty when workspace_volumes_s3files is empty."
  value       = try(module.workspace_s3files[0].bucket_name, "")
}

output "workspace_s3_owned_bucket_names" {
  description = "JSON-encoded map of each workspace_volumes_s3_owned volume (s3own-<name>) to the name of its bucket, where data for it is written."
  value       = jsonencode({ for claim, src in local.workspace_s3_sources : claim => src.bucket_name if startswith(claim, "s3own-") })
}

output "workspace_s3_bucket_owners" {
  description = "JSON-encoded map of each bucket the S3 volumes mount to the account that must own it."
  # Several volumes may share a bucket, and so its owner: group by bucket, then keep one.
  value = jsonencode({
    for bucket, owners in { for src in values(local.workspace_s3_sources) : src.bucket_name => src.owner... } : bucket => owners[0]
  })
}

output "workspace_fsx_file_system_id" {
  description = "ID of the FSx for Lustre file system holding the workspace_volumes_fsx volumes; empty when the list is empty."
  value       = try(module.workspace_fsx[0].id, "")
}

output "workspace_fsx_subnet_ids" {
  description = "Comma-separated subnet IDs of the FSx for Lustre file system, for resolving its zone; empty when the list is empty."
  value       = local.workspace_fsx_enabled ? module.vpc.private_subnet_ids[0] : ""
}

output "workspace_namespace_gids" {
  description = "JSON-encoded map of workspace namespace to its POSIX gid, which owns its shared files and runs its shared workspaces."
  value       = jsonencode(local.workspace_ns_gids)
}

# The volume inventory (workspace_storage.tf), one JSON list per kind of storage.
output "workspace_storage_efs_inventory" {
  description = "JSON-encoded list of the workspace_volumes_efs volumes, with the EFS file system holding them."
  value       = jsonencode(local.workspace_storage_fs_inventory["efs"])
}

output "workspace_storage_fsx_inventory" {
  description = "JSON-encoded list of the workspace_volumes_fsx volumes, with the FSx for Lustre file system holding them."
  value       = jsonencode(local.workspace_storage_fs_inventory["fsx"])
}

output "workspace_storage_s3files_inventory" {
  description = "JSON-encoded list of the workspace_volumes_s3files volumes, with the S3 Files file system holding them."
  value       = jsonencode(local.workspace_storage_fs_inventory["s3files"])
}

output "workspace_storage_s3_inventory" {
  description = "JSON-encoded list of the workspace_volumes_s3_owned and workspace_volumes_s3_external volumes, with the bucket holding each."
  value       = jsonencode(local.workspace_storage_s3_inventory)
}

output "workspace_storage_inventory" {
  description = "JSON-encoded list of the file systems and buckets holding the workspace_volumes_* volumes, with the volumes each holds."
  value       = jsonencode(local.workspace_storage_inventory)
}
