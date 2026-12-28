resource "proxmox_virtual_environment_vm" "vm" {
  name      = var.name
  node_name = var.proxmox_node
  started   = var.started
  on_boot   = var.on_boot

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
    bridge   = "vmbr0"
    model    = "virtio"
    firewall = true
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

# The Proxmox per-VM firewall requires the datacenter firewall to be enabled
# separately (`enable: 1` in `/etc/pve/firewall/cluster.fw`, or the cluster
# firewall `enabled` option in the UI/API). This module intentionally does not
# manage that cluster-wide setting, because it also applies to the other VMs on
# the host: their bridged traffic then passes the host's connection tracking.
# The host firewall option `nf_conntrack_allow_invalid: 1` must be set first.
# Without it Proxmox would likely drop traffic from a Pod to another Node's own
# address, because the replies return inside the Cilium tunnel.
#
# Ingress is accepted only from `var.firewall_allowed_sources`; other hosts on
# the LAN are dropped before Talos machine configuration loads and opens the
# Talos API. The allowed sources must include the Pod range: Cilium sends
# traffic from a Pod to another Node's own address outside the tunnel, so
# without it Hubble Relay and Metrics Server could be cut off. Outbound stays
# accepted (Proxmox's default output policy) so image pulls, DNS, cluster
# traffic and Pod egress work; the Talos machine firewall restricts the Node's
# own listening ports.
resource "proxmox_virtual_environment_firewall_options" "vm" {
  depends_on = [proxmox_virtual_environment_vm.vm]

  node_name = proxmox_virtual_environment_vm.vm.node_name
  vm_id     = proxmox_virtual_environment_vm.vm.vm_id

  enabled       = true
  input_policy  = "DROP"
  output_policy = "ACCEPT"
}

resource "proxmox_virtual_environment_firewall_rules" "allowed_sources" {
  depends_on = [proxmox_virtual_environment_vm.vm]

  node_name = proxmox_virtual_environment_vm.vm.node_name
  vm_id     = proxmox_virtual_environment_vm.vm.vm_id

  dynamic "rule" {
    for_each = var.firewall_allowed_sources
    content {
      type    = "in"
      action  = "ACCEPT"
      source  = rule.value
      iface   = "net0"
      comment = "Allow ingress from configured source"
    }
  }
}
