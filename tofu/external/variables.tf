variable "desec_token_id" {
  description = "Non-secret ID of the alexandria-cert-manager deSEC token created outside OpenTofu."
  type        = string
  nullable    = false

  validation {
    condition     = length(trimspace(var.desec_token_id)) > 0
    error_message = "desec_token_id must be a non-empty deSEC token ID."
  }
}

variable "tailnet_hosts" {
  description = "Tailnet address of each device that the policy names."
  type        = map(string)
  nullable    = false
}

variable "private_dns_address" {
  description = "Non-secret IPv4 address of the svc:private-dns Tailscale Service, supplied in git-ignored terraform.tfvars."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^(?:[0-9]{1,3}\\.){3}[0-9]{1,3}$", var.private_dns_address)) && can(cidrhost("${var.private_dns_address}/32", 0))
    error_message = "private_dns_address must be a non-empty IPv4 address."
  }
}

variable "tailnet_operator_login" {
  description = "Tailscale login of the operator, the only member of group:alexandria-users."
  type        = string
  nullable    = false

  validation {
    condition     = can(regex("^[^@*\\s]+@[^@*\\s]+$", var.tailnet_operator_login))
    error_message = "tailnet_operator_login must be one Tailscale login, such as name@example.com."
  }
}

variable "tailnet_shared_access" {
  description = "TCP ports that people outside the tailnet may reach on devices shared with them."
  type = list(object({
    login     = string
    host      = string
    tcp_ports = list(number)
  }))
  nullable = false

  validation {
    condition     = alltrue([for share in var.tailnet_shared_access : can(regex("^[^@*\\s]+@[^@*\\s]+$", share.login))])
    error_message = "Each login must be one Tailscale login, never a wildcard, group or autogroup."
  }

  validation {
    condition     = alltrue([for share in var.tailnet_shared_access : contains(keys(var.tailnet_hosts), share.host)])
    error_message = "Each host must be a device named in var.tailnet_hosts."
  }

  validation {
    condition = alltrue([
      for share in var.tailnet_shared_access :
      length(share.tcp_ports) > 0 && alltrue([for port in share.tcp_ports : port >= 1 && port <= 65535 && floor(port) == port])
    ])
    error_message = "Each share must list at least one TCP port from 1 to 65535."
  }
}
