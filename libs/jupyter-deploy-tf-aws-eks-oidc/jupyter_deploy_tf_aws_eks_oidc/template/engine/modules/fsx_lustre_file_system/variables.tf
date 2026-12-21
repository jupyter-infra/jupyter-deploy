variable "name" {
  description = "Name tag of the file system and its security group, and the security group's name prefix."
  type        = string
}

variable "security_group_description" {
  description = "Description of the security group admitting Lustre to the file servers."
  type        = string
}

variable "vpc_id" {
  description = "VPC of the file system."
  type        = string
}

variable "subnet_id" {
  description = "Subnet, and so availability zone, of the file system."
  type        = string
}

variable "client_security_group_id" {
  description = "Security group of the Lustre clients; the module admits the file servers on it."
  type        = string
}

variable "storage_capacity_gib" {
  description = "Storage capacity in GiB."
  type        = number
}

variable "throughput_mibps_per_tib" {
  description = "Throughput per TiB of storage, in MiB/s."
  type        = number
}

variable "root_squash" {
  description = "uid:gid that root on a client maps to."
  type        = string
}

variable "combined_tags" {
  type = map(string)
}
