locals {
  # Renovate cannot update the SHA-256; change it by hand with the version.
  talos_image_url      = "https://factory.talos.dev/image/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba/v1.15.0/nocloud-amd64.qcow2"
  talos_image_checksum = "20b23aedc2f89b16011c378bcc0fdb3841d588d18a6b5eda933023bc76a38482"

  # They take over the k3s Node addresses, so the two sets never run together.
  talos_nodes = {
    node01 = { name = "talos-node01", address = "192.168.0.10/24" }
    node02 = { name = "talos-node02", address = "192.168.0.11/24" }
    node03 = { name = "talos-node03", address = "192.168.0.12/24" }
  }

  # The three Nodes, the trusted control machine and the Pod range. Cilium sends
  # Pod traffic to another Node's own address outside the tunnel.
  talos_firewall_sources = [
    "192.168.0.10/32",
    "192.168.0.11/32",
    "192.168.0.12/32",
    "192.168.0.100/32",
    "10.42.0.0/16",
  ]
}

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
  started      = var.running_nodes == "k3s"
  on_boot      = var.running_nodes == "k3s"
}

resource "proxmox_download_file" "talos_image" {
  content_type       = "import"
  datastore_id       = "local"
  node_name          = var.proxmox_node
  url                = local.talos_image_url
  checksum           = local.talos_image_checksum
  checksum_algorithm = "sha256"
}

module "talos_vm" {
  source   = "./modules/talos-vm"
  for_each = local.talos_nodes

  proxmox_node             = var.proxmox_node
  datastore_id             = var.datastore_id
  name                     = each.value.name
  address                  = each.value.address
  gateway                  = var.node_gateway
  cores                    = 4
  memory                   = 8192
  disk_size                = 64
  image                    = proxmox_download_file.talos_image.id
  started                  = var.running_nodes == "talos"
  on_boot                  = var.running_nodes == "talos"
  firewall_allowed_sources = local.talos_firewall_sources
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
