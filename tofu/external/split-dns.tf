# Tailnet split DNS sends only cluster app names to the private DNS Tailscale
# Service (EDGE-04, EDGE-05). No other DNS setting, search path, or tailnet
# policy control is managed here.
#
# private_dns_address is the non-secret svc:private-dns Service address for the
# current cluster. It is supplied in the git-ignored
# tofu/external/terraform.tfvars, not committed: a rebuilt cluster may get a new
# address, so update that file, apply, and verify as described in
# docs/platform/private-dns-split.md. The readiness command reads the configured
# value from terraform.tfvars and compares it with the live Service address.
resource "tailscale_dns_split_nameservers" "apps" {
  domain      = "apps.justinhayes.me"
  nameservers = [var.private_dns_address]
}
