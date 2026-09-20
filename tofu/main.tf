module "vm" {
  source = "./modules/vm"

  for_each = var.nodes

  proxmox_node = var.proxmox_node
  vm_name      = each.value.name
  template_id  = var.template_vm_id
  datastore_id = var.datastore_id
  cores        = var.node_cores
  memory       = var.node_memory
  ipv4         = "${each.value.ipv4}/${var.node_subnet}"
  gateway      = var.node_gateway
  dns_servers  = var.dns_servers
  ci_user      = var.ci_user
  ssh_key      = var.ssh_public_key
}

moved {
  from = module.node
  to   = module.vm
}
