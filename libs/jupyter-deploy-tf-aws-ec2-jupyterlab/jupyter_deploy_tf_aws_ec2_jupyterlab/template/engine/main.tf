# Terraform provider configuration
terraform {
  # 1.5+: the engine uses `check` blocks (bedrock.tf).
  required_version = ">= 1.5.7"

  required_providers {
    aws = {
      # 5.84+, not 5.0: `neuron_devices` on the aws_ec2_instance_type data source (modules/ami_al2023)
      # first ships in 5.84.0; older versions fail validation on an unknown attribute.
      source  = "hashicorp/aws"
      version = ">= 5.84"
    }
    # The plan-time probe of Codex's model on Bedrock (bedrock.tf).
    external = {
      source  = "hashicorp/external"
      version = ">= 2.0"
    }
    local = {
      source  = "hashicorp/local"
      version = ">= 2.0"
    }
    null = {
      source  = "hashicorp/null"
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
  }
}

provider "aws" {
  region = var.region
}

data "aws_region" "current" {}
data "aws_partition" "current" {}
data "aws_caller_identity" "current" {
  # The auth model (and the caller-name derivation below) only makes sense for an IAM role
  # (assumed-role) or IAM user caller. Root and federated identities have no allowlist-able
  # role/user name, so fail the plan with a clear message rather than deriving a bogus name.
  lifecycle {
    postcondition {
      condition     = can(regex(":(assumed-role|user)/", self.arn))
      error_message = "This template must be deployed by an IAM role or IAM user. The current identity (${self.arn}) is not supported. Deploy as an assumed IAM role or an IAM user."
    }
  }
}
resource "random_id" "postfix" {
  byte_length = 4
}

locals {
  template_name    = "tf-aws-ec2-jupyterlab"
  template_version = "0.2.4"

  default_tags = {
    Source       = "jupyter-deploy"
    Template     = local.template_name
    Version      = local.template_version
    DeploymentId = random_id.postfix.hex
  }
  combined_tags = merge(
    local.default_tags,
    var.custom_tags,
  )
  doc_postfix = random_id.postfix.hex

  # Principals authorized to reach JupyterLab through the auth sidecar, by IAM name (unique
  # per account regardless of path). The caller is merged into the matching list so switching
  # callers produces no state diff (as long as every caller is declared in the right list).
  # For an assumed-role caller, arn is arn:aws:sts::<acct>:assumed-role/<RoleName>/<session>
  # (element 1 == RoleName); for a user, arn is arn:aws:iam::<acct>:user/<path...>/<name>.
  caller_is_user   = can(regex(":user/", data.aws_caller_identity.current.arn))
  caller_role_name = !local.caller_is_user ? element(split("/", data.aws_caller_identity.current.arn), 1) : ""
  caller_user_name = local.caller_is_user ? element(reverse(split("/", data.aws_caller_identity.current.arn)), 0) : ""

  auth_role_names = local.caller_is_user ? var.iam_role_names_allowlist : distinct(concat(var.iam_role_names_allowlist, [local.caller_role_name]))
  auth_user_names = local.caller_is_user ? distinct(concat(var.iam_user_names_allowlist, [local.caller_user_name])) : var.iam_user_names_allowlist
}

# Network module for VPC, subnet, security group (no EIP / Route53 — the proxy
# resolves the instance's public IP live and pins the self-signed cert, not the address)
module "network" {
  source              = "./modules/network"
  region              = var.region
  combined_tags       = local.combined_tags
  postfix             = local.doc_postfix
  has_efs_filesystems = length(var.additional_efs_mounts) > 0
}

# IAM role module for instance profile and policies
module "ec2_iam_role" {
  source              = "./modules/ec2_iam_role"
  region              = var.region
  combined_tags       = local.combined_tags
  postfix             = local.doc_postfix
  iam_role_prefix     = var.iam_role_prefix
  has_efs_filesystems = length(var.additional_efs_mounts) > 0
}

# Use the AMI module to select the appropriate AMI based on instance type
module "ami_al2023" {
  source        = "./modules/ami_al2023"
  instance_type = var.instance_type
}


# EC2 instance module
module "ec2_instance" {
  source                  = "./modules/ec2_instance"
  ami_id                  = coalesce(var.ami_id, module.ami_al2023.ami_id)
  instance_type           = var.instance_type
  vpc_id                  = module.network.vpc_id
  subnet_ids              = module.network.subnet_ids
  availability_zone       = var.availability_zone
  security_group_id       = module.network.security_group_id
  combined_tags           = local.combined_tags
  postfix                 = local.doc_postfix
  region                  = var.region
  min_root_volume_size_gb = var.min_root_volume_size_gb
  instance_profile_name   = module.ec2_iam_role.instance_profile_name
}

# Volumes module for EBS/EFS volumes
module "volumes" {
  source                = "./modules/volumes"
  region                = var.region
  combined_tags         = local.combined_tags
  postfix               = local.doc_postfix
  volume_size_gb        = var.volume_size_gb
  volume_type           = var.volume_type
  additional_ebs_mounts = var.additional_ebs_mounts
  additional_efs_mounts = var.additional_efs_mounts
  ebs_snapshot_ids      = var.ebs_snapshot_ids
  availability_zone     = module.ec2_instance.availability_zone
  subnet_id             = module.ec2_instance.subnet_id
  instance_id           = module.ec2_instance.id
  efs_security_group_id = module.network.efs_security_group_id
}

# S3 bucket module for storing deployment scripts and service configuration files.
# The SSM document that configures the instance pulls the script from this bucket.
# This is necessary because the SSM document size must be below 65kB.
# Note: cloudinit.sh and cloudinit-volumes.sh remain embedded in SSM for visibility
module "s3_bucket" {
  source             = "./modules/s3_bucket"
  bucket_name_prefix = "${var.s3_bucket_prefix}-${local.doc_postfix}"
  force_destroy      = true
  script_files       = local.all_script_files
  combined_tags      = local.combined_tags
}

# 'services.tf' configures the EC2 instance using the modules above to:
# 1. create a SSM-document for the cloudinit script
# 2. upload configurations files in ../services to the EC2 instance
#   2.1. cloudinit, volume init
#   2.2. docker-compose, dockerfiles, config files and scripts to /opt/docker
#   2.3. command scripts in ../services/commands to /usr/local/bin
# 3. create a SSM-instance association to run it automatically

# 'commands.tf' configure the jupyter-deploy commands (e.g. 'jd host status'):
# 1. create SSM-documents for each command
# 2. referencing the file locations within the EC2 instance root dir
# as uploaded 'by services.tf'

# 'waiter.tf' creates a null_resource to await the full setup of the EC2 instance:
# 1. successful execution of the cloudinit script
# 2. successful start of the docker services (jupyter, traefik, auth sidecar)
