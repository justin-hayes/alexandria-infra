# OpenTofu owns the whole tailnet policy (EDGE-05). Edits made in the Tailscale
# admin console are drift and the next apply removes them. The Operator's OAuth
# client is created outside OpenTofu so that its secret never enters state
# (EDGE-09). Split DNS for apps.justinhayes.me is managed in split-dns.tf.
locals {
  tailnet_users = "group:alexandria-users"
  gateway_ip    = "192.168.0.240"
  private_dns   = "svc:private-dns"

  tailnet_hosts = {
    alexandria = "100.83.99.84"
    dev01      = "100.77.140.13"
    mouseion   = "100.70.76.80"
    pve        = "100.101.171.103"
  }

  # Nothing outside the group may reach the Gateway or private DNS.
  tailnet_edge_tcp = ["${local.gateway_ip}:443", "${local.private_dns}:53"]
  tailnet_edge_udp = ["${local.private_dns}:53"]

  tailnet_outsiders = distinct(concat(
    ["tag:k8s-operator", "tag:alexandria-platform"],
    var.tailnet_shared_access[*].login,
  ))
}

resource "tailscale_acl" "tailnet" {
  acl = jsonencode({
    groups = {
      (local.tailnet_users) = [var.tailnet_operator_login]
    }

    tagOwners = {
      "tag:k8s-operator"        = ["autogroup:admin"]
      "tag:alexandria-platform" = ["tag:k8s-operator"]
    }

    hosts = local.tailnet_hosts

    grants = concat(
      [
        # Each user's own devices, which is what the tailnet is used for today.
        { src = [local.tailnet_users], dst = ["autogroup:self"], ip = ["*"] },
        { src = [local.tailnet_users], dst = ["${local.gateway_ip}/32"], ip = ["tcp:443"] },
        { src = [local.tailnet_users], dst = [local.private_dns], ip = ["tcp:53", "udp:53"] },
      ],
      [
        for share in var.tailnet_shared_access : {
          src = [share.login]
          dst = [share.host]
          ip  = [for port in share.tcp_ports : "tcp:${port}"]
        }
      ],
    )

    autoApprovers = {
      routes   = { "${local.gateway_ip}/32" = ["tag:alexandria-platform"] }
      services = { (local.private_dns) = ["tag:alexandria-platform"] }
    }

    # The ssh and nodeAttrs sections are unchanged from the imported policy.
    ssh = [
      {
        action = "check"
        src    = ["autogroup:member"]
        dst    = ["autogroup:self"]
        users  = ["autogroup:nonroot", "root"]
      },
    ]
    nodeAttrs = [
      { target = ["autogroup:member"], attr = ["funnel"] },
    ]

    # Tailscale runs these at plan and rejects a policy that fails one.
    tests = concat(
      [
        {
          src    = local.tailnet_users
          proto  = "tcp"
          accept = local.tailnet_edge_tcp
          deny   = ["${local.gateway_ip}:80", "192.168.0.1:443", "${local.private_dns}:443"]
        },
        {
          src    = local.tailnet_users
          proto  = "udp"
          accept = local.tailnet_edge_udp
          deny   = ["${local.gateway_ip}:443"]
        },
        # Tests resolve autogroup:self only for a login, not for a group.
        {
          src    = var.tailnet_operator_login
          proto  = "tcp"
          accept = ["dev01:22", "mouseion:443"]
        },
      ],
      [
        for outsider in local.tailnet_outsiders : {
          src   = outsider
          proto = "tcp"
          deny  = local.tailnet_edge_tcp
        }
      ],
      [
        for outsider in local.tailnet_outsiders : {
          src   = outsider
          proto = "udp"
          deny  = local.tailnet_edge_udp
        }
      ],
      [
        for share in var.tailnet_shared_access : {
          src    = share.login
          proto  = "tcp"
          accept = [for port in share.tcp_ports : "${share.host}:${port}"]
        }
      ],
    )
  })

  lifecycle {
    prevent_destroy = true
  }
}
