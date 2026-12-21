# A single-AZ, KMS-encrypted FSx for Lustre file system reachable from one client security
# group, with root squash always on.
# Lustre (TCP 988 and 1018-1023) runs both ways: between the file servers, from the clients
# to the servers, and from the servers back to the clients. So the module also admits the
# file servers on the client group. Terraform drops a new group's default egress rule, so
# each direction is a rule of its own.
resource "aws_security_group" "this" {
  name_prefix = "${var.name}-"
  description = var.security_group_description
  vpc_id      = var.vpc_id
  tags        = merge(var.combined_tags, { Name = var.name })

  lifecycle {
    create_before_destroy = true
  }
}

locals {
  # The ports FSx for Lustre requires open between servers and clients (AWS docs, "File
  # system access control with Amazon VPC"):
  lustre_ports = {
    # LNet, the Lustre network layer: every client and server listens on TCP 988.
    "988" = { from = 988, to = 988 }
    # LNet opens its connections from reserved source ports (below 1024, which only root
    # can bind, so a peer knows the kernel opened them); FSx uses 1018-1023.
    "1018-1023" = { from = 1018, to = 1023 }
  }
  # "<peer>-<ports>" => the rule: peer "servers" (this group itself) or "clients".
  rules = merge([
    for peer in ["servers", "clients"] : {
      for name, p in local.lustre_ports : "${peer}-${name}" => merge(p, { peer = peer })
    }
  ]...)
}

resource "aws_vpc_security_group_ingress_rule" "this" {
  for_each = local.rules

  security_group_id            = aws_security_group.this.id
  description                  = each.value.peer == "servers" ? "Lustre between the file servers" : "Lustre from the clients"
  ip_protocol                  = "tcp"
  from_port                    = each.value.from
  to_port                      = each.value.to
  referenced_security_group_id = each.value.peer == "servers" ? aws_security_group.this.id : var.client_security_group_id
  tags                         = var.combined_tags
}

resource "aws_vpc_security_group_egress_rule" "this" {
  for_each = local.rules

  security_group_id            = aws_security_group.this.id
  description                  = each.value.peer == "servers" ? "Lustre between the file servers" : "Lustre back to the clients"
  ip_protocol                  = "tcp"
  from_port                    = each.value.from
  to_port                      = each.value.to
  referenced_security_group_id = each.value.peer == "servers" ? aws_security_group.this.id : var.client_security_group_id
  tags                         = var.combined_tags
}

# The file servers connect back to the clients: admit them on the client group.
resource "aws_vpc_security_group_ingress_rule" "clients_from_servers" {
  for_each = local.lustre_ports

  security_group_id            = var.client_security_group_id
  description                  = "Lustre from the ${var.name} file servers"
  ip_protocol                  = "tcp"
  from_port                    = each.value.from
  to_port                      = each.value.to
  referenced_security_group_id = aws_security_group.this.id
  tags                         = var.combined_tags
}

resource "aws_fsx_lustre_file_system" "this" {
  deployment_type             = "PERSISTENT_2"
  file_system_type_version    = "2.15"
  storage_type                = "SSD"
  storage_capacity            = var.storage_capacity_gib
  per_unit_storage_throughput = var.throughput_mibps_per_tib
  data_compression_type       = "LZ4"
  subnet_ids                  = [var.subnet_id]
  security_group_ids          = [aws_security_group.this.id]

  # The caller adds a node to NoSquashNids for as long as it needs root, and removes it.
  # Terraform cannot: the provider omits an empty no_squash_nids from updates.
  root_squash_configuration {
    root_squash    = var.root_squash
    no_squash_nids = []
  }

  # Daily backups, kept a week; deleting the file system keeps a final backup, until an
  # admin deletes it.
  automatic_backup_retention_days = 7
  copy_tags_to_backups            = true
  skip_final_backup               = false

  tags = merge(var.combined_tags, { Name = var.name })

  depends_on = [
    aws_vpc_security_group_ingress_rule.this,
    aws_vpc_security_group_egress_rule.this,
    aws_vpc_security_group_ingress_rule.clients_from_servers,
  ]

  lifecycle {
    # Owned by the caller (above).
    ignore_changes = [root_squash_configuration[0].no_squash_nids]
  }
}
