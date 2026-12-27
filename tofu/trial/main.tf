locals {
  talos_image_url      = "https://factory.talos.dev/image/376567988ad370138ad8b2698212367b8edcb69b5fd68c80be1f2ec7d603b4ba/v1.15.0/nocloud-amd64.qcow2"
  talos_image_checksum = "20b23aedc2f89b16011c378bcc0fdb3841d588d18a6b5eda933023bc76a38482"

  trial_vms = {
    trial01 = {
      name    = "trial01"
      address = "192.168.0.17/24"
    }
    trial02 = {
      name    = "trial02"
      address = "192.168.0.18/24"
    }
  }
}

resource "proxmox_download_file" "talos_image" {
  content_type       = "import"
  datastore_id       = var.image_datastore_id
  node_name          = var.proxmox_node
  url                = local.talos_image_url
  checksum           = local.talos_image_checksum
  checksum_algorithm = "sha256"
}

module "talos_vm" {
  source   = "../modules/talos-vm"
  for_each = local.trial_vms

  proxmox_node = var.proxmox_node
  datastore_id = var.vm_datastore_id
  name         = each.value.name
  address      = each.value.address
  cores        = 2
  memory       = 3072
  disk_size    = 32
  image        = proxmox_download_file.talos_image.id
  gateway      = var.gateway
  started      = var.started
}
