terraform {
  required_version = "= 1.12.6"
  required_providers {
    desec = {
      source  = "Valodim/desec"
      version = "= 0.6.1"
    }
  }
}

provider "desec" {
  # Administration credentials come from the environment only:
  # DESEC_API_TOKEN (optional DESEC_API_URI). Never store them in HCL or state.
}
