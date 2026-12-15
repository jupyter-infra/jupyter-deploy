variable "name" {
  description = "Name tag of the file system and its security group, the security group's name prefix, and the sync role's name prefix."
  type        = string
}

variable "bucket_name_prefix" {
  description = "Name prefix, and Name tag, of the bucket behind the file system."
  type        = string
}

variable "noncurrent_version_days" {
  description = "Days the bucket keeps an object version after a newer one, or a delete, replaces it."
  type        = number
}

variable "security_group_description" {
  description = "Description of the security group admitting NFS to the mount targets."
  type        = string
}

variable "vpc_id" {
  description = "VPC of the mount targets."
  type        = string
}

variable "subnet_ids" {
  description = "Subnets that each get a mount target."
  type        = list(string)
}

variable "subnet_count" {
  description = "Length of subnet_ids, which must be known at plan to count the mount targets."
  type        = number
}

variable "client_security_group_id" {
  description = "Security group of the NFS clients."
  type        = string
}

variable "mount_principal_arns" {
  description = "IAM principals that may mount and write, without root access."
  type        = list(string)
}

variable "root_principal_arns" {
  description = "IAM principals that may also act as root on the file system; may be empty."
  type        = list(string)
}

variable "combined_tags" {
  type = map(string)
}
