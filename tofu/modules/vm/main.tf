resource "proxmox_virtual_environment_vm" "vm" {
  name      = var.vm_name
  node_name = var.proxmox_node
  started   = var.started
  on_boot   = var.on_boot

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

  lifecycle {
    ignore_changes = [initialization[0].user_account[0].keys]
  }
}

output "vm_name" {
  value = var.vm_name
}

# Planned settings, for tofu test, which cannot read a module's resources.
output "planned" {
  value = {
    name        = proxmox_virtual_environment_vm.vm.name
    started     = proxmox_virtual_environment_vm.vm.started
    on_boot     = proxmox_virtual_environment_vm.vm.on_boot
    address     = proxmox_virtual_environment_vm.vm.initialization[0].ip_config[0].ipv4[0].address
    clone_vm_id = one(proxmox_virtual_environment_vm.vm.clone[*].vm_id)
    disks       = [for d in proxmox_virtual_environment_vm.vm.disk : [d.interface, d.size]]
    cores       = proxmox_virtual_environment_vm.vm.cpu[0].cores
    memory      = proxmox_virtual_environment_vm.vm.memory[0].dedicated
    protection  = proxmox_virtual_environment_vm.vm.protection
    keys        = proxmox_virtual_environment_vm.vm.initialization[0].user_account[0].keys
  }
}

moved {
  from = proxmox_virtual_environment_vm.node
  to   = proxmox_virtual_environment_vm.vm
}
