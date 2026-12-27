terraform {
  # OpenTofu enforces this only in a .tofu file. In a .tf file it is ignored.
  required_version = "1.13.13"
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "= 0.112.0"
    }
  }
}

provider "proxmox" {
  # Credentials via env vars: PROXMOX_VE_ENDPOINT, PROXMOX_VE_API_TOKEN
  endpoint = var.proxmox_endpoint
}
