variable "proxmox_endpoint" {
  description = "PVE endpoint, e.g. https://pve:8006/"
  type        = string
}

variable "proxmox_node" {
  description = "PVE node name hosting the trial VMs"
  type        = string
  default     = "pve"
}

variable "image_datastore_id" {
  description = "Datastore for the imported Talos image (import content enabled)"
  type        = string
  default     = "local"
}

variable "vm_datastore_id" {
  description = "Datastore for the trial VM disks and cloud-init drives"
  type        = string
  default     = "local-lvm"
}

variable "gateway" {
  description = "IPv4 gateway for the static trial addresses"
  type        = string
  default     = "192.168.0.1"
}

variable "started" {
  description = "Whether to start the trial VMs"
  type        = bool
  default     = true
}
