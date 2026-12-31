terraform {
  # 1.5+: the engine uses `check` blocks (main.tf, workspaces.tf, workspace_bedrock.tf).
  required_version = ">= 1.5.7"

  required_providers {
    aws = {
      # 6.65+: the S3 Files resources (workspace_storage_s3files.tf), which Terraform validates even
      # with S3 Files off; 6.x also carries the per-resource `region` attribute of the ECR Public
      # token below. A project locked to an older provider fails on the version, not on an
      # unknown resource type.
      source  = "hashicorp/aws"
      version = ">= 6.65"
    }
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = ">= 2.30"
    }
    # 3.0+, not 2.14: the `kubernetes`/`exec` and `registries` provider attributes and the
    # `set = [...]` list on helm_release below are all v3 syntax, which v2 cannot parse.
    helm = {
      source  = "hashicorp/helm"
      version = ">= 3.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.0"
    }
    time = {
      source  = "hashicorp/time"
      version = ">= 0.9"
    }
    archive = {
      source  = "hashicorp/archive"
      version = ">= 2.0"
    }
    null = {
      source  = "hashicorp/null"
      version = ">= 3.0"
    }
    # The plan-time owner check of external buckets (workspace_storage_s3.tf): no AWS
    # provider data source reads a bucket's owner.
    external = {
      source  = "hashicorp/external"
      version = ">= 2.0"
    }
  }
}

provider "aws" {
  region = var.region
}

# Authenticates the Karpenter chart pull from oci://public.ecr.aws (platform_karpenter.tf), the only
# public.ecr.aws chart source in this template. Anonymous pulls share a 500 GB/month non-adjustable
# ECR Public quota keyed on source IP, which CI runners exhaust for reasons unrelated to us -- a plan
# then dies on `429 toomanyrequests: Data limit exceeded`. Authenticating moves us to a per-account
# quota and 10 pulls/s instead of 1. See issue #411.
#
# The helm provider re-fetches the chart to render a diff, so this is on the path of every plan, not
# just an apply. Being a data source, the 12h token is re-read each run and cannot go stale -- which
# is the failure the upstream Karpenter docs work around by telling you to `helm registry logout`.
#
# Commercial partition only: ECR Public is served from us-east-1 and us-west-2 alone, and a caller in
# aws-us-gov or aws-cn cannot sign against either, so those partitions skip the token and keep the
# anonymous pull the template used before. `region` here rather than a second aliased provider -- an
# aliased provider is configured whenever anything references it, so it would validate credentials
# against us-east-1 STS on every run even at count = 0, defeating the guard in the partitions it
# exists to protect.
data "aws_ecrpublic_authorization_token" "public_ecr" {
  count  = data.aws_partition.current.partition == "aws" ? 1 : 0
  region = "us-east-1"
}

provider "kubernetes" {
  host                   = module.eks_cluster.cluster_endpoint
  cluster_ca_certificate = base64decode(module.eks_cluster.cluster_ca_certificate)
  exec {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "aws"
    args        = ["eks", "get-token", "--cluster-name", module.eks_cluster.cluster_name, "--region", var.region]
  }
}

provider "helm" {
  # Empty outside the commercial partition, which leaves the pull anonymous. A comprehension over the
  # count-ed token yields [] when it has no instances, so there is no index to fall out of range.
  registries = [
    for token in data.aws_ecrpublic_authorization_token.public_ecr : {
      url      = "oci://public.ecr.aws"
      username = token.user_name
      password = token.password
    }
  ]

  kubernetes = {
    host                   = module.eks_cluster.cluster_endpoint
    cluster_ca_certificate = base64decode(module.eks_cluster.cluster_ca_certificate)
    exec = {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "aws"
      args        = ["eks", "get-token", "--cluster-name", module.eks_cluster.cluster_name, "--region", var.region]
    }
  }
}

data "aws_region" "current" {}
data "aws_partition" "current" {}
data "aws_caller_identity" "current" {}

resource "random_id" "postfix" {
  byte_length = 4

  # Domain ownership guard (see dns.tf). It fires here, not on a resource of its own,
  # because it needs this deployment's cluster name: known at plan on every run once the
  # id exists; on a first deploy, checked at apply as soon as the id is generated, before
  # any AWS resource starts (they all depend on the id).
  lifecycle {
    postcondition {
      condition = alltrue([
        for owner in values(local.domain_record_owners) : owner == null || owner == "${var.cluster_name_prefix}-${self.hex}"
      ])
      error_message = "${local.full_domain} already routes to another live deployment: ${join(", ", local.domain_record_live_owners)}. Pick another subdomain, or tear that deployment down first."
    }
  }
}

locals {
  template_name    = "tf-aws-eks-oidc"
  template_version = "0.5.1"

  default_tags = {
    Source       = "jupyter-deploy"
    Template     = local.template_name
    Version      = local.template_version
    DeploymentId = random_id.postfix.hex
  }
  combined_tags        = merge(local.default_tags, var.custom_tags)
  cluster_name         = "${var.cluster_name_prefix}-${random_id.postfix.hex}"
  resource_name_prefix = local.cluster_name
  # The start of the template's bucket names: lowercase (S3), with the cluster name prefix
  # cut so that "<prefix>-<postfix>-<suffix>-" fits the bucket module's 36 characters,
  # for any cluster_name_prefix (the random postfix keeps the name unique).
  # suffix => bucket name prefix.
  bucket_name_prefixes = {
    for suffix in ["build", "s3files", "s3own"] : suffix => "${substr(lower(var.cluster_name_prefix), 0, 36 - length("-${random_id.postfix.hex}-${suffix}-"))}-${random_id.postfix.hex}-${suffix}-"
  }
}

locals {
  full_domain         = var.subdomain != "" ? "${var.subdomain}.${var.domain}" : var.domain
  workspaces_base_url = "https://${local.full_domain}/workspaces"
}

module "vpc" {
  source               = "./modules/vpc"
  resource_name_prefix = local.resource_name_prefix
  combined_tags        = local.combined_tags
  private_subnet_tags  = { "karpenter.sh/discovery" = local.cluster_name }
}

# On destroy: cleans up resources NOT in Terraform state that block VPC deletion.
# 1. Deletes Route53 records created by external-dns (dies with cluster, can't self-clean)
# 2. Waits for NLBs provisioned by the cloud controller to be fully removed
#
# Destroy ordering (via depends_on):
#   helm_release.workspace_router destroyed
#     → this script runs (DNS cleanup + NLB poll/force-delete)
#       → module.vpc destroyed (IGW detaches cleanly)
resource "null_resource" "wait_for_lb_cleanup" {
  triggers = {
    vpc_id         = module.vpc.vpc_id
    igw_id         = module.vpc.igw_id
    region         = var.region
    hosted_zone_id = data.aws_route53_zone.domain.zone_id
    full_domain    = local.full_domain
    cluster_name   = local.cluster_name
  }

  # The script is rendered at destroy time, NOT stored in triggers: a trigger change
  # replaces this resource, and a replacement runs the destroy provisioner, i.e. this
  # whole teardown against a live cluster during `jd up`.
  provisioner "local-exec" {
    when        = destroy
    interpreter = ["/bin/bash", "-c"]
    quiet       = true
    command = templatefile("${path.module}/local-destroy-cleanup.sh.tftpl", {
      vpc_id         = self.triggers.vpc_id
      region         = self.triggers.region
      hosted_zone_id = self.triggers.hosted_zone_id
      full_domain    = self.triggers.full_domain
      cluster_name   = self.triggers.cluster_name
    })
  }

  lifecycle {
    # Older deployments still hold the rendered script in their state's triggers: ignore
    # it, so dropping it does not replace the resource and run the old teardown on a live
    # cluster.
    # Drop at v1.0.
    ignore_changes = [triggers["script"]]
  }

  # On destroy, the CSI volume reaper waits for this script to terminate the Karpenter
  # instances its volumes may be attached to.
  depends_on = [null_resource.reap_csi_volumes]
}

module "eks_cluster" {
  source                     = "./modules/eks_cluster"
  cluster_name               = local.cluster_name
  kubernetes_version         = var.kubernetes_version
  cluster_role_arn           = module.cluster_role.role_arn
  cluster_log_retention_days = var.cluster_log_retention_days
  vpc_id                     = module.vpc.vpc_id
  private_subnet_ids         = module.vpc.private_subnet_ids
  public_subnet_ids          = module.vpc.public_subnet_ids
  combined_tags              = local.combined_tags
}

# Caller identity detection: the caller is dynamically merged into the
# admin_role_names or admin_user_names set so that switching callers produces
# no state diff (as long as all callers are declared in the appropriate list).
locals {
  caller_is_user   = can(regex(":user/", data.aws_caller_identity.current.arn))
  caller_role_name = !local.caller_is_user ? element(split("/", data.aws_caller_identity.current.arn), 1) : ""
  caller_user_name = local.caller_is_user ? regex(":user/(.+)$", data.aws_caller_identity.current.arn)[0] : ""

  all_admin_role_names = toset(
    !local.caller_is_user
    ? distinct(concat(var.admin_role_names, [local.caller_role_name]))
    : var.admin_role_names
  )
  all_admin_user_names = toset(
    local.caller_is_user
    ? distinct(concat(var.admin_user_names, [local.caller_user_name]))
    : var.admin_user_names
  )
}

data "aws_iam_role" "admin" {
  for_each = local.all_admin_role_names
  name     = each.value
}

data "aws_iam_user" "admin" {
  for_each  = local.all_admin_user_names
  user_name = each.value
}

resource "aws_eks_access_entry" "admin_role" {
  for_each          = data.aws_iam_role.admin
  cluster_name      = module.eks_cluster.cluster_name
  principal_arn     = each.value.arn
  kubernetes_groups = ["cluster-workspace-admin"]
}

resource "aws_eks_access_policy_association" "admin_role" {
  for_each      = data.aws_iam_role.admin
  cluster_name  = module.eks_cluster.cluster_name
  principal_arn = each.value.arn
  policy_arn    = "arn:${data.aws_partition.current.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"

  access_scope {
    type = "cluster"
  }

  depends_on = [aws_eks_access_entry.admin_role]
}

resource "aws_eks_access_entry" "admin_user" {
  for_each          = data.aws_iam_user.admin
  cluster_name      = module.eks_cluster.cluster_name
  principal_arn     = each.value.arn
  kubernetes_groups = ["cluster-workspace-admin"]
}

resource "aws_eks_access_policy_association" "admin_user" {
  for_each      = data.aws_iam_user.admin
  cluster_name  = module.eks_cluster.cluster_name
  principal_arn = each.value.arn
  policy_arn    = "arn:${data.aws_partition.current.partition}:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"

  access_scope {
    type = "cluster"
  }

  depends_on = [aws_eks_access_entry.admin_user]
}

# AMI type resolved at root (not inside a module) to keep it plan-time-stable.
# A data source inside a module with depends_on gets deferred to apply-time,
# making ami_type "known after apply" and forcing a node-group replacement every
# re-apply. At the root there is no depends_on, so the lookup is stable.
data "aws_ec2_instance_type" "platform" {
  # Use the first type to determine the AMI family (GPU/Neuron/ARM/standard).
  # All types in the list should be from the same family.
  instance_type = var.platform_instance_types[0]
}

locals {
  platform_ami_type = (
    length(try(data.aws_ec2_instance_type.platform.gpus, [])) > 0 ? "AL2023_x86_64_NVIDIA" :
    length(try(data.aws_ec2_instance_type.platform.neuron_devices, [])) > 0 ? "AL2023_x86_64_NEURON" :
    !contains(try(data.aws_ec2_instance_type.platform.supported_architectures, ["x86_64"]), "x86_64") ? "AL2023_ARM_64_STANDARD" :
    "AL2023_x86_64_STANDARD"
  )
}

# Cross-variable validation: platform_max_size must be >= platform_min_size.
# variable validation blocks can only reference their own variable, so this
# cross-field check lives here as a plan-time assertion instead.
check "platform_node_group_size" {
  assert {
    condition     = var.platform_max_size >= var.platform_min_size
    error_message = "platform_max_size (${var.platform_max_size}) must be >= platform_min_size (${var.platform_min_size})."
  }
}

# ── Platform managed node group ───────────────────────────────────────────────
# Hosts control-plane-only pods: Karpenter controller, KEDA operator,
# jupyter-k8s operator, CoreDNS, cert-manager, external-dns.
# Routing and workspace pods run on Karpenter-managed NodePools.
# min=2 ensures one node per AZ for HA.

resource "aws_eks_node_group" "platform" {
  cluster_name = module.eks_cluster.cluster_name
  # Static "platform" (not "${cluster_name}-platform") for a friendly `jd pool list` name.
  # Node group names are unique per-CLUSTER, not per-account (ARN: .../<cluster>/<name>/<uuid>),
  # so multiple stacks each having a "platform" node group is safe.
  # Do NOT add create_before_destroy here: with a static name, a forced replacement (e.g. a
  # change to platform_instance_types / platform_disk_size_gb / ami_type — all ForceNew) would
  # try to create a second node group also named "platform" in the same cluster before
  # destroying the old one → ResourceInUseException. Plain destroy-then-create avoids that.
  node_group_name = "platform"
  node_role_arn   = module.node_role.role_arn
  subnet_ids      = module.vpc.private_subnet_ids
  ami_type        = local.platform_ami_type
  instance_types  = var.platform_instance_types
  disk_size       = var.platform_disk_size_gb

  labels = {
    "jupyter-deploy/role" = "platform"
  }

  scaling_config {
    min_size     = var.platform_min_size
    max_size     = var.platform_max_size
    desired_size = var.platform_min_size
  }

  # Cluster Autoscaler manages desired_size within min/max — Terraform must not
  # reset it on jd up or it will fight CA and terminate nodes CA scaled up.
  lifecycle {
    ignore_changes = [scaling_config[0].desired_size]
  }

  tags = local.combined_tags

  # null_resource.reap_csi_volumes: on destroy, the reaper runs once these nodes are gone.
  depends_on = [null_resource.core_node_addons, null_resource.reap_csi_volumes]
}

module "oauth_secret" {
  source        = "./modules/secret"
  secret_prefix = "${local.resource_name_prefix}-oauth"
  secret_value  = var.oauth_app_client_secret
  region        = data.aws_region.current.id
  combined_tags = local.combined_tags
}

resource "aws_eks_identity_provider_config" "dex" {
  cluster_name = module.eks_cluster.cluster_name

  oidc {
    identity_provider_config_name = "dex"
    issuer_url                    = "https://${local.full_domain}/dex"
    client_id                     = "kubectl-oidc"
    username_claim                = "preferred_username"
    username_prefix               = "github:"
    groups_claim                  = "groups"
    groups_prefix                 = "github:"
  }

  # Depends on the cluster only: the association takes ~10 min and does not need
  # dex reachable, so it runs in parallel with the addons and platform releases.
}
