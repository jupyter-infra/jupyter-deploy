# Details

## Networking

The template creates a VPC with public and private subnets across two availability zones. EKS nodes run in private subnets; the Network Load Balancer (NLB) sits in public subnets and forwards HTTPS/443 to Traefik pods.

Amazon Route 53 manages DNS. The template references a Hosted Zone for your domain (which must already exist) and relies on external-dns to create DNS records pointing your subdomain to the NLB.

## TLS

Public TLS terminates at the NLB with an AWS Certificate Manager (ACM) certificate that the template requests for `<subdomain>.<domain>` and validates via DNS against your hosted zone.

The NLB then **re-encrypts** to Traefik, so nothing crosses the VPC in plaintext. Traefik presents a certificate from a private CA that cert-manager mints inside the cluster; the NLB does not verify it, so it needs no public trust. cert-manager therefore makes no AWS API calls and holds no IAM role.

The NLB registers only nodes labeled `jupyter-deploy/role=routing` as targets, matching where Traefik runs.

Behind Traefik, every hop to the routing components (Dex, OAuth2 Proxy, Authmiddleware, web UI) also uses TLS 1.3, with certificates from the same private CA.

## Compute

The cluster runs three kinds of node pool, each dedicated to a different job and each with its own autoscaling policy:

- **platform** — an EKS managed node group for the control-plane-only pods: the jupyter-k8s operator, Karpenter, KEDA, CoreDNS, cert-manager and external-dns. The Cluster Autoscaler keeps it between `platform_min_size` and `platform_max_size`.
- **routing** — a Karpenter NodePool for the ingress and auth tier (Traefik, Dex, OAuth2 Proxy, Authmiddleware, web UI). It is always on, and grows with the KEDA-scaled routing pods.
- **workspace pools** — one Karpenter NodePool per `workspace_nodepools` entry (default `workspace-cpu`), plus an optional GPU pool. These scale to zero, so idle workspace capacity costs nothing.

A single `jupyter-deploy/role` label drives pod placement. Every node carries it (`platform`, `routing`, `workspaces`, and any role you define), and every pod selects its tier through a matching `nodeSelector`. The Karpenter pools carry the role as a **taint** as well, so a pod without the matching toleration can never land on them — that is what keeps workspace pods off the routing nodes, and workloads meant for one workspace pool out of another. The `platform` node group stays untainted, because a nodeSelector alone already steers the platform pods there.

The platform node group auto-detects its EKS-optimized AMI type from the first entry in `platform_instance_types`:
- CPU x86_64 instances → AL2023_x86_64_STANDARD
- CPU arm64 instances → AL2023_ARM_64_STANDARD
- GPU x86_64 instances → AL2023_x86_64_NVIDIA
- Neuron instances → AL2023_x86_64_NEURON

Karpenter nodes resolve their AMI through the `al2023@latest` alias on each EC2NodeClass instead.

[AutoScaling](autoscaling.md) covers pool sizing and how capacity scales. Run `jd pool list` to inspect the pools of a running deployment.

## Workspace Storage

The EBS CSI driver provisions each workspace home volume as an EBS volume of the `ebs-sc` StorageClass.

An Amazon Data Lifecycle Manager (DLM) policy snapshots each workspace volume:
- when `workspace_volume_snapshots_enabled` is `true` (the default)
- every `workspace_volume_snapshot_interval_hours` hours
- keeping the latest `workspace_volume_snapshot_retain_count` snapshots of each volume.

Snapshots outlive their volume, so you can restore a deleted workspace from them.

`jd down` deletes the snapshots this policy took, which it tags `SnapshotPolicy = workspace-volumes`, including those from an earlier version of the policy.

## Application Images

The template optionally creates infrastructure for building custom workspace images:

- **ECR repository** — One repository per application type (e.g. `jupyterlab-v1.0.0`). Stores the built container images.
- **CodeBuild project** — Builds Dockerfiles from the `applications/` directory in your project and pushes to ECR.
- **IAM role** — CodeBuild service role with permissions for ECR push and CloudWatch Logs.

The template builds the JupyterLab application image automatically on first deploy when `workspace_app_jupyterlab_use = true`.

The JupyterLab image ships the Claude Code and Codex CLIs, at the versions pinned by
`workspace_app_claude_code_version` and `workspace_app_codex_version`. Both call Amazon
Bedrock with the workspace's own credentials; see [Bedrock access](#bedrock-access).

Real-time collaboration (**jupyter-server-documents**) runs on shared cards only; private cards do not install it.
A workspace created on an earlier template version keeps its image, collaboration included, until a cluster admin patches its `spec.image`, which also refills the card's environment.

With `enable_default_vscode_app = true`, the template also builds the VS Code image from
`applications/vscode/`: the same base and coding agents, with the SSH server from the
[workspace-websocket-proxy](https://github.com/jupyter-infra/workspace-websocket-proxy) project as
the main process instead of JupyterLab. See [Desktop Apps](desktop-apps.md).

With `enable_default_kirocrew_app = true`, workspaces from the Kiro Crew card run that image too,
started with a script that installs **Kiro Crew** onto the home volume and keeps its gateway
running beside the SSH server. See [Kiro Crew](kiro-crew.md).

## Access and Permissions

Two layers govern access to the cluster: **IAM** controls who can reach the
Kubernetes API and administer the cluster, and **RBAC** controls what authenticated
GitHub teams can do with workspaces. Team sign-in itself goes through GitHub OAuth via
Dex. See [Team Isolation](team-isolation.md) for granting teams access.

### IAM

The template creates several IAM roles:

- **Cluster role** — The EKS control plane assumes this role.
- **Node roles** — One per node group, with managed policies for ECR pull, EKS worker nodes, and CNI.
- **Pod identity associations** — external-dns uses EKS Pod Identity for Route 53 access.
- **Admin access entries** — The template always authorizes the caller's IAM principal; roles in `admin_role_names` and users in `admin_user_names` get cluster admin permissions and workspace admin group membership.
- **Workspace Bedrock roles** — One per workspace namespace with Bedrock access, bound to the namespace's `workspace` service account through EKS Pod Identity; see [Bedrock access](#bedrock-access).

### Bedrock access

When `workspace_bedrock_enabled = true`, workspaces get AWS credentials limited to
invoking Amazon Bedrock models, so that `claude` and `codex` work in a workspace terminal
with no setup:

- Every workspace namespace holds a `workspace` service account, which the operator
  assigns to each new workspace.
- Each namespace with Bedrock gets its own IAM role, so CloudTrail attributes calls to
  the team's namespace. A `workspace_namespaces` entry opts out with `bedrock = "false"`.
- The role may invoke the models matching `workspace_bedrock_model_patterns`, only
  through the cross-region inference profiles of `workspace_bedrock_inference_scope`:
  `geo` keeps requests in the deployment region's geography (e.g. `us.` profiles),
  `global` lets Bedrock serve them from any region. Bedrock offers the OpenAI models
  through `us.` and `global.` profiles only, so Codex needs `global` outside the US.
- Changes reach a workspace on its next start.

In an account that never used a model, the first invocation enables it through an AWS
Marketplace subscription, which the workspace roles cannot start: an admin invokes each model
once first (and submits Anthropic's one-time first-time-use form). See
[Bedrock Integration](bedrock-integration.md) for the steps.

## Shared Storage

Each `workspace_volumes_*` variable creates one file system or bucket the first time it lists a volume:
- `workspace_volumes_efs`: an encrypted EFS file system with elastic throughput, mounted by the EFS CSI driver; AWS Backup keeps daily backups for 35 days.
- `workspace_volumes_s3files`: an S3 Files file system on a versioned bucket, mounted by the EFS CSI driver.
- `workspace_volumes_fsx`: a `PERSISTENT_2` FSx for Lustre file system in the first private subnet's zone, sized by `workspace_storage_fsx_size_gib` and `workspace_storage_fsx_throughput_mibps_per_tib`, mounted by the FSx CSI driver; daily backups kept 7 days.
- `workspace_volumes_s3_owned` and `workspace_volumes_s3_external`: S3 buckets mounted read-only by the Mountpoint for S3 CSI driver; owned buckets are versioned.

`workspace_shared_storage_termination_protection` (`enabled` by default) refuses a plan that deletes a file system or bucket.

See [Shared Storage](shared-storage.md) to declare volumes and attach them to cards.

## Helm charts

The template installs the following Helm releases:

| Chart | Namespace | Purpose |
|-------|-----------|---------|
| traefik-crds | Router namespace | Traefik CRDs (IngressRoute, Middleware, etc.) |
| jupyter-k8s | Operator namespace | Workspace operator, extension API server, CRDs |
| jupyter-k8s-aws-oidc | Router namespace | Traefik, Dex, OAuth2 Proxy, Authmiddleware, web UI |
| karpenter | `karpenter` | Karpenter node-autoscaler controller |
| karpenter-nodepools (local) | `karpenter` | Karpenter NodePool + EC2NodeClass definitions (routing, workspaces) |
| keda | `keda` | Event-driven autoscaling for the routing tier |
| cluster-autoscaler | `kube-system` | Autoscaler for the platform managed node group |
| prometheus | `monitoring` | Metrics server (scaling source for KEDA) |
| aws-for-fluent-bit | `kube-system` | Pod log shipping to CloudWatch (optional, `enable_component_logging`) |
| nvidia-device-plugin | `kube-system` | Registers GPU capacity on GPU pool nodes (optional; a pool entry setting `accelerator = "nvidia"` pulls it in) |
| github-rbac (local) | Shared namespace | Namespace-scoped RBAC for the GitHub teams of each workspace namespace |
| workspace-defaults (local) | Shared namespace | `WorkspaceTemplate`s and workspace-ingress NetworkPolicy in each workspace namespace |
| workspace-isolation (local) | Shared namespace | Keeps workspace pods off the shared file servers: workspace-egress NetworkPolicy in each workspace namespace, and an admission policy refusing workspace pods that may bind ports below 1024 (warning only without FSx) |

The template pulls the operator, router, and Karpenter charts from OCI or public Helm repositories. Override the chart versions and OCI references to test against a staging registry.

### RBAC

The template deploys a `github-rbac` local chart that creates namespace-scoped Role and RoleBinding resources:

- Each workspace namespace gets a Role granting workspace CRUD permissions: `default` alone when `workspace_namespaces` is empty, else one namespace per entry.
- RoleBindings associate the Role with GitHub teams: every `oauth_allowed_teams` team when `workspace_namespaces` is empty, else only the entry's `teams`.
- Every `oauth_allowed_teams` team gets a read-only (`get`/`list`) Role in `workspace_shared_namespace` for discovering shared `WorkspaceTemplate` and `WorkspaceAccessStrategy` resources.
- Roles in `admin_role_names` and users in `admin_user_names` additionally get a `cluster-workspace-admin` ClusterRoleBinding for cross-namespace workspace management.

## Presets

The template provides two variable presets:
- **`defaults-all.tfvars`** — comprehensive preset with all recommended values (prompts only for domain, subdomain, OAuth credentials, and teams)
- **`defaults-base.tfvars`** — minimal preset that additionally prompts for node group configuration

## Requirements

| Name | Version |
|---|---|
| terraform | >= 1.5.7 |
| aws | >= 6.65 |
| kubernetes | >= 2.30 |
| helm | >= 3.0 |
| random | >= 3.0 |
| time | >= 0.9 |
| archive | >= 2.0 |
| null | >= 3.0 |
| external | >= 2.0 |

## Terraform Modules

| Name | Location |
|---|---|
| `vpc` | `template/engine/modules/vpc` |
| `eks_cluster` | `template/engine/modules/eks_cluster` |
| `node_group` | `template/engine/modules/node_group` |
| `iam_role` | `template/engine/modules/iam_role` |
| `iam_policy` | `template/engine/modules/iam_policy` |
| `application` | `template/engine/modules/application` |
| `codebuild_job` | `template/engine/modules/codebuild_job` |
| `ecr` | `template/engine/modules/ecr` |
| `s3_bucket` | `template/engine/modules/s3_bucket` |
| `secret` | `template/engine/modules/secret` |

## Inputs

| Name | Type | Default | Description |
|---|---|---|---|
| cluster_name_prefix | `string` | `jupyter-deploy-eks` | Prefix for the EKS cluster name (template appends a unique suffix) |
| region | `string` | `us-west-2` | AWS region where to deploy the resources |
| kubernetes_version | `string` | `1.37` | Kubernetes version for the EKS cluster |
| domain | `string` | Required | Domain name for workspace URLs (must have a Route 53 hosted zone) |
| subdomain | `string` | Required | Subdomain prefix for workspace URLs |
| oauth_app_client_id | `string` | Required | Client ID of the GitHub OAuth app |
| oauth_app_client_secret | `string` | Required | Client secret of the GitHub OAuth app |
| oauth_allowed_teams | `list(string)` | Required | GitHub teams to allow access, in `org:team` format |
| platform_instance_types | `list(string)` | `["m5.large"]` | Instance types for the `platform` managed node group |
| platform_disk_size_gb | `number` | `50` | Root volume size for `platform` nodes |
| platform_min_size | `number` | `2` | Minimum size of the `platform` node group (one node per AZ) |
| platform_max_size | `number` | `3` | Maximum size of the `platform` node group |
| routing_instance_categories | `list(string)` | `["c", "m"]` | Instance categories Karpenter may pick for routing nodes |
| routing_instance_generation_min | `string` | `6` | Minimum instance generation for routing nodes |
| routing_disk_size_gb | `number` | `50` | Root volume size for routing nodes |
| routing_max_cpu | `string` | `32` | Ceiling on total vCPU of the routing pool |
| routing_max_memory | `string` | `128Gi` | Ceiling on total memory of the routing pool |
| workspace_nodepools | `list(map(string))` | `workspace-cpu` (alias `cpu`), `workspace-gpu` (alias `gpu`) | Karpenter workspace pools, each with its own instance families, CPU/memory ceilings and the `workspace_templates` cards it offers (`templates`); `alias` names the built-in pool the flags pick: `cpu`, always required, takes the CPU flags' cards, and only `enable_default_gpu_pool` deploys `gpu` |
| node_expire_after | `string` | `504h` | Maximum node lifetime before Karpenter recycles it |
| workspace_namespaces | `list(map(string))` | `[]` | Workspace namespaces and the GitHub teams granted each; empty = every team in `default`, offered every card; an entry's `templates` lists the cards it offers on top of the default card |
| admin_role_names | `list(string)` | `[]` | IAM role names to grant cluster and workspace admin (list all callers for stable state) |
| admin_user_names | `list(string)` | `[]` | IAM user names to grant cluster and workspace admin (list all callers for stable state) |
| cluster_log_retention_days | `number` | `30` | Days to retain EKS cluster CloudWatch logs |
| custom_tags | `map(string)` | `{}` | Tags added to all AWS resources |
| workspace_operator_namespace | `string` | `jupyter-k8s-system` | Namespace for the workspace operator |
| workspace_router_namespace | `string` | `jupyter-k8s-router` | Namespace for routing components |
| workspace_shared_namespace | `string` | `jupyter-k8s-shared` | Namespace for shared workspace resources |
| workspace_operator_chart_oci | `string` | See preset | OCI reference for the jupyter-k8s Helm chart |
| workspace_operator_chart_version | `string` | See preset | Version of the jupyter-k8s chart |
| workspace_router_chart_oci | `string` | See preset | OCI reference for the aws-oidc router chart |
| workspace_router_chart_version | `string` | See preset | Version of the aws-oidc chart |
| traefik_crd_chart_version | `string` | `1.15.0` | Version of the Traefik CRDs chart |
| workspaces_idle_shutdown_enabled | `bool` | `true` | Enable automatic idle shutdown for workspaces |
| workspaces_idle_shutdown_timeout_default | `number` | `60` | Default idle timeout in minutes (5-1440) |
| workspaces_idle_shutdown_timeout_min | `number` | `15` | Minimum idle timeout users can set (advanced; lower values mainly serve testing) |
| workspaces_idle_shutdown_timeout_max | `number` | `480` | Maximum idle timeout users can set (15-1440) |
| workspace_app_jupyterlab_use | `bool` | `true` | Build and deploy the JupyterLab workspace image |
| workspace_app_jupyterlab_app_type | `string` | `jupyterlab` | Application type identifier for the workspace template |
| workspace_app_jupyterlab_image_name | `string` | See preset | ECR repository name for the JupyterLab image |
| workspace_app_jupyterlab_image_build | `string` | `v1` | Build tag (increment to trigger rebuild) |
| workspace_app_claude_code_version | `string` | See preset | Claude Code version installed in the JupyterLab image |
| workspace_app_codex_version | `string` | See preset | Codex CLI version installed in the JupyterLab image |
| workspace_app_vscode_image_name | `string` | See preset | ECR repository name for the VS Code image |
| workspace_app_vscode_image_build | `string` | `v1` | Build tag (increment to trigger rebuild) |
| workspace_app_ws_proxy_image_name | `string` | See preset | ECR repository name for the ws-proxy sidecar copy |
| workspace_app_ws_proxy_image_build | `string` | `v1` | Build tag of the sidecar copy (increment to copy again) |
| workspace_bedrock_enabled | `bool` | `true` | Give workspaces Bedrock credentials for Claude Code and Codex; a `workspace_namespaces` entry opts out with `bedrock = "false"` |
| workspace_bedrock_inference_scope | `string` | `geo` | Inference profiles workspaces use: `geo` (requests stay in the region's geography) or `global` |
| workspace_bedrock_model_patterns | `list(string)` | `["anthropic.claude-*", "openai.gpt-*"]` | Bedrock model IDs workspaces may invoke (IAM wildcards) |
| workspace_bedrock_codex_model_probe_enabled | `bool` | `true` | Whether the plan checks which OpenAI models the account can call, so Codex skips the others |
| workspace_volume_snapshots_enabled | `bool` | `true` | Snapshot workspace volumes on a schedule (Data Lifecycle Manager); `jd down` deletes the snapshots |
| workspace_volume_snapshot_interval_hours | `number` | `24` | Hours between two snapshots of a workspace volume (1, 2, 3, 4, 6, 8, 12 or 24) |
| workspace_volume_snapshot_retain_count | `number` | `7` | Scheduled snapshots kept per workspace volume |
| workspace_templates | `list(map(string))` | `jupyterlab`, `jupyterlab-shared`, `vscode`, `kirocrew`, `jupyterlab-gpu`, `jupyterlab-gpu-shared`, `vscode-gpu` | Workspace cards; `alias` names the built-in role a card plays; `app = "vscode"` makes a VS Code card (and builds its image), `app = "kirocrew"` a Kiro Crew card (on the same image), `access = "shared"` a card whose workspaces every namespace member opens, `volumes` the `workspace_volumes_*` volumes it mounts (`efs-`, `s3files-`, `fsx-`) |
| workspace_volumes_efs | `list(map(string))` | `[]` | EFS volumes cards mount through their `volumes` key, one directory per namespace (`sharing = "namespace"`) or per user (`sharing = "user"`); empty = no file system |
| workspace_volumes_s3files | `list(map(string))` | `[]` | S3 Files volumes, as `workspace_volumes_efs`, on a bucket the template creates; empty = no file system |
| workspace_volumes_fsx | `list(map(string))` | `[]` | FSx for Lustre volumes, as `workspace_volumes_efs`; empty = no file system |
| workspace_storage_fsx_size_gib | `number` | `1200` | Storage capacity of the FSx file system (1200 or a multiple of 2400); grows in place, never shrinks |
| workspace_storage_fsx_throughput_mibps_per_tib | `number` | `125` | Throughput of the FSx file system per TiB (125, 250, 500 or 1000) |
| workspace_volumes_s3_owned | `list(map(string))` | `[]` | S3 buckets the template creates, which cards mount read-only as `s3own-<name>`; entries naming the same bucket share it |
| workspace_volumes_s3_external | `list(map(string))` | `[]` | Existing S3 buckets cards mount read-only as `s3ext-<name>`; the template never modifies them |
| workspace_shared_storage_termination_protection | `string` | `enabled` | `enabled` refuses a change that deletes a shared storage file system and its files (removing the last volume of a file system type, or any change that requires destroying the file system); `jd down` deletes them either way |
| enable_shared_workspaces | `bool` | `true` | Add the card with alias `jupyterlab-shared`, whose workspaces every member of the namespace opens and manages, to the `workspace_nodepools` entry with alias `cpu`, and `jupyterlab-gpu-shared` to the one with alias `gpu` |
| enable_default_vscode_app | `bool` | `false` | Add the card with alias `vscode` to the `workspace_nodepools` entry with alias `cpu`, which builds the VS Code image; users open its workspaces in VS Code, Cursor or Kiro over SSH with the `kubectl workspace` plugin |
| enable_default_kirocrew_app | `bool` | `false` | Add the card with alias `kirocrew` to the `workspace_nodepools` entry with alias `cpu`; its workspaces run the VS Code image with a Kiro Crew gateway, which users reach from the Kiro Crew desktop app over SSH |
| enable_default_gpu_pool | `bool` | `false` | Deploy the `workspace_nodepools` entry with alias `gpu` |
| nvidia_device_plugin_version | `string` | See preset | Version of the NVIDIA device plugin chart (the template installs it when any pool entry sets `accelerator = "nvidia"`) |

## Outputs

| Name | Description |
|---|---|
| `cluster_name` | Name of the EKS cluster |
| `cluster_endpoint` | API server endpoint URL for the EKS cluster |
| `platform_mng_names` | Names of the EKS managed node groups |
| `cluster_arn` | ARN of the EKS cluster |
| `cluster_ca_certificate` | Base64-encoded CA certificate for the EKS cluster |
| `region` | AWS region hosting the cluster |
| `deployment_id` | Unique deployment identifier |
| `vpc_id` | ID of the VPC hosting the EKS cluster |
| `workspace_operator_namespace` | Kubernetes namespace for the workspace operator controller |
| `workspace_router_namespace` | Kubernetes namespace for routing components |
| `workspace_shared_namespace` | Kubernetes namespace for shared workspace resources |
| `workspace_base_url` | Base URL for workspace access |
| `get_started_url` | URL to the web UI |
| `secret_arn` | ARN of the Secrets Manager secret storing the OAuth app client secret |
| `jupyterlab_image_uri` | ECR image URI for the JupyterLab workspace image |
| `vscode_image_uri` | ECR image URI for the VS Code workspace image; empty unless a pool lists a `workspace_templates` card with `app = "vscode"` or `"kirocrew"` (`enable_default_vscode_app`, `enable_default_kirocrew_app`) |
| `ws_proxy_image_uri` | ECR image URI of the ws-proxy sidecar copy run by VS Code and Kiro Crew workspace pods; empty unless a pool lists a `workspace_templates` card with `app = "vscode"` or `"kirocrew"` (`enable_default_vscode_app`, `enable_default_kirocrew_app`) |
| `kubeconfig_path` | Path to the local kubeconfig file for this cluster |
| `workspace_bedrock_roles` | JSON-encoded map of workspace namespace to the IAM role granting its workspaces Bedrock |
| `acm_certificate_arn` | ARN of the ACM certificate for the deployment domain |
| `workspace_efs_file_system_id` | ID of the EFS file system holding the `workspace_volumes_efs` volumes; empty when the list is empty |
| `workspace_s3files_file_system_id` | ID of the S3 Files file system holding the `workspace_volumes_s3files` volumes; empty when the list is empty |
| `workspace_s3files_bucket_name` | Name of the bucket behind the S3 Files file system |
| `workspace_fsx_file_system_id` | ID of the FSx for Lustre file system holding the `workspace_volumes_fsx` volumes; empty when the list is empty |
| `workspace_s3_owned_bucket_names` | JSON map of each `workspace_volumes_s3_owned` volume (`s3own-<name>`) to the bucket its data is written to |
| `workspace_namespace_gids` | JSON-encoded map of workspace namespace to its POSIX gid |
