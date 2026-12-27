terraform {
  # OpenTofu enforces this only in a .tofu file. In a .tf file it is ignored.
  required_version = "1.13.13"
  required_providers {
    desec = {
      source  = "Valodim/desec"
      version = "= 0.6.1"
    }
    tailscale = {
      source  = "tailscale/tailscale"
      version = "= 0.30.0"
    }
  }
}

provider "desec" {
  # Administration credentials come from the environment only:
  # DESEC_API_TOKEN (optional DESEC_API_URI). Never store them in HCL or state.
}

provider "tailscale" {
  # Administration credentials come from the environment only:
  # TAILSCALE_API_KEY. Never store them in HCL or state.
}
