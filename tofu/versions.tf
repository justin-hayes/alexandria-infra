# PROTO TYPE — throwaway skeleton, not production
terraform {
  required_version = ">= 1.5"
  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.112.0"
    }
  }
}

provider "proxmox" {
  # Credentials via env vars: PROXMOX_VE_ENDPOINT, PROXMOX_VE_API_TOKEN
  endpoint = var.proxmox_endpoint
}