resource "proxmox_virtual_environment_vm" "vm" {
  name      = var.vm_name
  node_name = var.proxmox_node

  clone {
    vm_id = var.template_id
    full  = true # independent disk; template 9000 debian-13-cloud
  }

  cpu {
    cores = var.cores
    type  = "host"
  }

  memory {
    dedicated = var.memory
  }

  dynamic "disk" {
    for_each = var.disk_size == null ? [] : [var.disk_size]

    content {
      datastore_id = var.datastore_id
      interface    = "scsi0"
      size         = disk.value
    }
  }

  dynamic "disk" {
    for_each = var.data_disk_size == null ? [] : [var.data_disk_size]

    content {
      datastore_id = var.datastore_id
      interface    = "scsi1"
      size         = disk.value
    }
  }

  protection = var.protection

  serial_device {
    device = "socket" # required for Debian 12+/cloud-image resizes
  }

  initialization {
    datastore_id = var.datastore_id

    dns {
      servers = var.dns_servers
    }

    ip_config {
      ipv4 {
        address = var.ipv4 # static, e.g. 192.168.0.10/24
        gateway = var.gateway
      }
    }

    user_account {
      username = var.ci_user
      keys     = [var.ssh_key]
    }
  }
}

output "vm_name" {
  value = var.vm_name
}

moved {
  from = proxmox_virtual_environment_vm.node
  to   = proxmox_virtual_environment_vm.vm
}
