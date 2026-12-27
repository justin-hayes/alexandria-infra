resource "proxmox_virtual_environment_vm" "vm" {
  name      = var.name
  node_name = var.proxmox_node
  started   = var.started

  bios    = "ovmf"
  machine = "q35"

  agent {
    enabled = false
  }

  cpu {
    cores = var.cores
    type  = "host"
  }

  memory {
    dedicated = var.memory
    floating  = 0
  }

  efi_disk {
    datastore_id      = var.datastore_id
    file_format       = "raw"
    type              = "4m"
    pre_enrolled_keys = false
  }

  disk {
    datastore_id = var.datastore_id
    interface    = "scsi0"
    size         = var.disk_size
    cache        = "writethrough"
    import_from  = var.image
  }

  scsi_hardware = "virtio-scsi-pci"

  network_device {
    bridge = "vmbr0"
    model  = "virtio"
  }

  serial_device {
    device = "socket"
  }

  initialization {
    datastore_id = var.datastore_id

    dns {
      servers = [var.gateway]
    }

    ip_config {
      ipv4 {
        address = var.address
        gateway = var.gateway
      }
    }
  }
}
