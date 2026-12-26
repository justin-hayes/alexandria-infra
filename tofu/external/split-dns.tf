# Tailnet split DNS sends only cluster app names to the private DNS Tailscale
# Service (EDGE-04, EDGE-05). No other DNS setting, search path, or tailnet
# policy control is managed here.
#
# private_dns_address is the svc:private-dns Service address for the current
# cluster, recorded for justin-hayes/alexandria-platform#4. A rebuilt cluster
# may get a new address; update this value, apply, and verify as described in
# docs/platform/private-dns-split.md. The readiness command reads this committed
# line and compares it with the live Service address.
locals {
  private_dns_address = "100.89.187.172"
}

resource "tailscale_dns_split_nameservers" "apps" {
  domain      = "apps.justinhayes.me"
  nameservers = [local.private_dns_address]
}
