variable "proxmox_endpoint" {
  description = "PVE endpoint, e.g. https://pve:8006/"
  type        = string
}

variable "proxmox_node" {
  description = "PVE node name hosting the VMs"
  type        = string
  default     = "pve"
}

variable "template_vm_id" {
  description = "Proxmox template to clone from (9000 debian-13-cloud)"
  type        = number
  default     = 9000
}

variable "datastore_id" {
  description = "Datastore for disks + cloud-init drive"
  type        = string
  default     = "local-lvm"
}

variable "ssh_public_key" {
  description = "Public key seeded into the Standalone VMs other than control01 via cloud-init"
  type        = string
}

variable "control_ssh_public_key" {
  description = "Public key seeded into control01 via cloud-init"
  type        = string
}

variable "ci_user" {
  description = "Cloud-init user"
  type        = string
  default     = "justin"
}

# Networking (decided: static /24 on 192.168.0.0/24, gateway .1)
variable "node_gateway" {
  type    = string
  default = "192.168.0.1"
}

variable "dns_servers" {
  type    = list(string)
  default = ["1.1.1.1", "8.8.8.8"]
}

variable "standalone_gateway" {
  type    = string
  default = "192.168.0.1"
}

variable "standalone_subnet" {
  type    = string
  default = "24"
}

variable "standalone_vms" {
  description = "Standalone VMs managed independently from the Nodes"
  type = map(object({
    name           = string
    ipv4           = string
    cores          = number
    memory         = number
    disk_size      = number
    data_disk_size = optional(number)
    protection     = optional(bool, false)
  }))
  default = {
    db01 = {
      name           = "db01"
      ipv4           = "192.168.0.15"
      cores          = 2
      memory         = 4096
      disk_size      = 32
      data_disk_size = 50
      protection     = true
    }
    obj01 = {
      name           = "obj01"
      ipv4           = "192.168.0.16"
      cores          = 1
      memory         = 2048
      disk_size      = 32
      data_disk_size = 50
      protection     = true
    }
    control01 = {
      name       = "control01"
      ipv4       = "192.168.0.17"
      cores      = 2
      memory     = 4096
      disk_size  = 32
      protection = true
    }
  }
}
