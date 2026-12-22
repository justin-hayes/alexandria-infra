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

module "standalone_vm" {
  source = "./modules/vm"

  for_each = var.standalone_vms

  proxmox_node   = var.proxmox_node
  vm_name        = each.value.name
  template_id    = var.template_vm_id
  datastore_id   = var.datastore_id
  cores          = each.value.cores
  memory         = each.value.memory
  disk_size      = each.value.disk_size
  data_disk_size = each.value.data_disk_size
  protection     = each.value.protection
  ipv4           = "${each.value.ipv4}/${var.standalone_subnet}"
  gateway        = var.standalone_gateway
  dns_servers    = var.dns_servers
  ci_user        = var.ci_user
  ssh_key        = var.ssh_public_key
}

moved {
  from = module.node
  to   = module.vm
}
