# The token itself is created in deSEC outside OpenTofu; only its non-secret ID
# enters this root. OpenTofu manages only its policies, never the zone or its
# site and mail records (EDGE-08).
resource "desec_token_policy" "default" {
  token_id   = var.desec_token_id
  perm_write = false

  lifecycle {
    prevent_destroy = true
  }
}

resource "desec_token_policy" "apps_acme_challenge_txt" {
  token_id   = var.desec_token_id
  perm_write = true
  domain     = "justinhayes.me"
  subname    = "_acme-challenge.apps"
  type       = "TXT"

  # deSEC rejects a policy when the token has no default policy yet.
  depends_on = [desec_token_policy.default]

  lifecycle {
    prevent_destroy = true
  }
}
