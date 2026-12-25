variable "desec_token_id" {
  description = "Non-secret ID of the alexandria-cert-manager deSEC token created outside OpenTofu."
  type        = string
  nullable    = false

  validation {
    condition     = length(trimspace(var.desec_token_id)) > 0
    error_message = "desec_token_id must be a non-empty deSEC token ID."
  }
}
