variable "proxmox_node" {
  type = string
}

variable "vm_name" {
  type = string
}

variable "template_id" {
  type = number
}

variable "datastore_id" {
  type = string
}

variable "cores" {
  type = number
}

variable "memory" {
  type = number
}

variable "disk_size" {
  type    = number
  default = null
}

variable "data_disk_size" {
  type    = number
  default = null
}

variable "protection" {
  type    = bool
  default = false
}

variable "ipv4" {
  type = string
}

variable "gateway" {
  type = string
}

variable "dns_servers" {
  type = list(string)
}

variable "ci_user" {
  type = string
}

variable "ssh_key" {
  type = string
}

variable "started" {
  description = "Whether to start the VM"
  type        = bool
  default     = true
}

variable "on_boot" {
  description = "Whether to start the VM when the Proxmox host boots"
  type        = bool
  default     = true
}
