variable "proxmox_node" {
  description = "PVE node name hosting the VM"
  type        = string
}

variable "datastore_id" {
  description = "Datastore for VM disks and the cloud-init drive"
  type        = string
}

variable "name" {
  description = "VM name"
  type        = string
}

variable "address" {
  description = "Static IPv4 address in CIDR notation from cloud-init"
  type        = string
}

variable "gateway" {
  description = "IPv4 gateway for the static address"
  type        = string
}

variable "cores" {
  type = number
}

variable "memory" {
  description = "Dedicated memory in MiB, without ballooning"
  type        = number
}

variable "disk_size" {
  description = "scsi0 size in GiB"
  type        = number
}

variable "image" {
  description = "Imported image file ID for scsi0"
  type        = string
}

variable "started" {
  description = "Whether to start the VM"
  type        = bool
  default     = true
}
