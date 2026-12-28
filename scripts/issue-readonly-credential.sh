#!/usr/bin/env bash
#
# Issue the 30-day alexandria-readonly client certificate (ACCESS-08).
# Run on the trusted control machine. The private key must never be committed.

set -euo pipefail

die() {
  printf 'Error: %s\n' "$1" >&2
  exit 1
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "missing required command: $1"
}

require_command readlink
SCRIPT_PATH=$(readlink -f -- "${BASH_SOURCE[0]}") || die "cannot resolve script path"
ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "$SCRIPT_PATH")/.." && pwd -P) \
  || die "cannot resolve repository root"

# The readiness command (scripts/verify_platform.py) reads the same user,
# context and default path.
IDENTITY="alexandria-readonly"
LIFETIME_SECONDS=2592000
STAGING_DIR=""

cleanup() {
  if [[ -n "$STAGING_DIR" && -d "$STAGING_DIR" ]]; then
    rm -rf -- "$STAGING_DIR"
  fi
}
trap cleanup EXIT

usage() {
  cat <<'EOF'
Usage:
  issue-readonly-credential.sh [--out FILE] [--admin-kubeconfig FILE]
                               [--admin-context NAME]

Create a private key on the control machine, request a 30-day client
certificate for alexandria-readonly from the Kubernetes signing API, approve
the request with the admin context, and write a kubeconfig with mode 0600.
Running it again renews the credential.

Defaults:
  --out               ~/.kube/alexandria-readonly.config
  --admin-kubeconfig  ~/.kube/config
  --admin-context     the kube_context_* that cluster_platform selects in
                      ansible/group_vars/all/vars.yml

A file inside the repository, a symlink, the admin kubeconfig and any file
that is not an earlier alexandria-readonly credential are never written. The
private key is never printed.
EOF
}

# The value of one plain top-level variable in group_vars.
group_variable() {
  local value
  value=$(sed -n "s/^$1:[[:space:]]*[\"']\{0,1\}\([^[:space:]#\"']*\).*$/\1/p" \
    "$ROOT_DIR/ansible/group_vars/all/vars.yml") \
    || die "cannot read $1 from group_vars"
  [[ -n "$value" ]] || die "$1 is missing from group_vars"
  printf '%s' "$value"
}

# cluster_platform, only when its whole value is k3s or talos: Ansible and the
# readiness command refuse anything else, so reading a part of it is not enough.
cluster_platform() {
  local file="$ROOT_DIR/ansible/group_vars/all/vars.yml" lines
  local value="(k3s|talos|\"k3s\"|\"talos\"|'k3s'|'talos')"
  local whole="^cluster_platform:[[:space:]]+$value([[:space:]]+#.*)?[[:space:]]*$"
  # Every such line, with an indented one below it, which YAML would join to it.
  lines=$(awk '/^cluster_platform:/ { print; key = 1; next }
    key && /^[[:space:]]+[^[:space:]#]/ { print } { key = 0 }' "$file") \
    || die "cannot read cluster_platform from group_vars"
  [[ -n "$lines" ]] || die "cluster_platform is missing from group_vars"
  [[ "$lines" != *$'\n'* && "$lines" =~ $whole ]] \
    || die "cluster_platform in group_vars must be k3s or talos, not '${lines#cluster_platform: }'"
  value=${BASH_REMATCH[1]//[\"\']/}
  printf '%s' "$value"
}

main() {
  local out="" admin_kubeconfig="" admin_context=""
  while (( $# )); do
    case "$1" in
      --out)
        (( $# >= 2 )) || die "--out requires a file"
        out="$2"
        shift 2
        ;;
      --admin-kubeconfig)
        (( $# >= 2 )) || die "--admin-kubeconfig requires a file"
        admin_kubeconfig="$2"
        shift 2
        ;;
      --admin-context)
        (( $# >= 2 )) || die "--admin-context requires a name"
        admin_context="$2"
        shift 2
        ;;
      --help|-h)
        usage
        exit 0
        ;;
      *)
        die "unknown option: $1"
        ;;
    esac
  done

  require_command kubectl
  require_command openssl
  require_command base64
  require_command realpath
  require_command stat
  require_command mktemp

  [[ -n "$out" ]] || out="${HOME:?HOME is not set}/.kube/$IDENTITY.config"
  [[ -n "$admin_kubeconfig" ]] || admin_kubeconfig="${HOME:?HOME is not set}/.kube/config"
  if [[ -z "$admin_context" ]]; then
    local platform
    platform=$(cluster_platform) || exit 1
    admin_context=$(group_variable "kube_context_$platform") || exit 1
  fi

  [[ ! -L "$out" ]] || die "refusing symlink for output file: $out"
  local target root out_dir
  target=$(realpath -m -- "$out") || die "cannot resolve output file: $out"
  root=$(realpath -m -- "$ROOT_DIR") || die "cannot resolve repository root"
  if [[ "$target" == "$root" || "$target" == "$root/"* ]]; then
    die "refusing to write the key inside the repository: $out"
  fi
  [[ "$target" != "$(realpath -m -- "$admin_kubeconfig")" ]] \
    || die "refusing to overwrite the admin kubeconfig: $out"
  if [[ -e "$target" ]]; then
    [[ -f "$target" ]] || die "output is not a regular file: $out"
    grep -qx "current-context: $IDENTITY" -- "$target" \
      || die "refusing to overwrite a file that is not an $IDENTITY credential: $out"
  fi

  umask 077
  out_dir=$(dirname -- "$target")
  mkdir -p -- "$out_dir" || die "cannot create output directory: $out_dir"
  [[ "$(stat -c '%u' -- "$out_dir")" == "$UID" ]] \
    || die "output directory is not owned by the current user: $out_dir"
  (( (0$(stat -c '%a' -- "$out_dir") & 022) == 0 )) \
    || die "output directory permissions are too open: $out_dir"
  STAGING_DIR=$(mktemp -d "$out_dir/.issue-readonly-credential.XXXXXX") \
    || die "cannot create staging directory"

  local -a admin=(kubectl --kubeconfig "$admin_kubeconfig" --context "$admin_context")
  local server cluster_ca
  server=$("${admin[@]}" config view --raw --minify --flatten \
    -o 'jsonpath={.clusters[0].cluster.server}') \
    || die "cannot read the API server address from the admin context"
  cluster_ca=$("${admin[@]}" config view --raw --minify --flatten \
    -o 'jsonpath={.clusters[0].cluster.certificate-authority-data}') \
    || die "cannot read the cluster CA from the admin context"
  [[ "$server" == https://* ]] || die "admin context has no HTTPS API server"
  [[ -n "$cluster_ca" ]] || die "admin context has no cluster CA certificate"

  local key="$STAGING_DIR/client.key"
  local csr="$STAGING_DIR/client.csr"
  local cert="$STAGING_DIR/client.crt"
  local config="$STAGING_DIR/kubeconfig"
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 \
    -out "$key" >/dev/null || die "failed to generate the private key"
  # No organisation: it would become a group, whose rights would outlive the
  # removal of the user's binding.
  openssl req -new -key "$key" -out "$csr" -subj "/CN=$IDENTITY" \
    >/dev/null || die "failed to create the certificate request"

  # A new name each time, so that renewal does not collide with an old request.
  local request request_data
  request="$IDENTITY-$(date -u +%Y%m%d%H%M%S)-$$"
  request_data=$(base64 -w0 -- "$csr") || die "cannot encode the certificate request"
  "${admin[@]}" create -f - >/dev/null <<EOF || die "failed to submit the certificate request"
{
  "apiVersion": "certificates.k8s.io/v1",
  "kind": "CertificateSigningRequest",
  "metadata": {"name": "$request"},
  "spec": {
    "request": "$request_data",
    "signerName": "kubernetes.io/kube-apiserver-client",
    "expirationSeconds": $LIFETIME_SECONDS,
    "usages": ["client auth"]
  }
}
EOF
  "${admin[@]}" certificate approve "$request" >/dev/null \
    || die "failed to approve the certificate request $request"

  local issued="" attempt
  for (( attempt = 0; attempt < 60; attempt++ )); do
    issued=$("${admin[@]}" get certificatesigningrequest "$request" \
      -o 'jsonpath={.status.certificate}') \
      || die "cannot read the certificate request $request"
    [[ -z "$issued" ]] || break
    sleep 1
  done
  [[ -n "$issued" ]] || die "no certificate was issued for $request within 60 seconds"
  printf '%s' "$issued" | base64 -d > "$cert" || die "cannot decode the issued certificate"

  [[ "$(openssl x509 -in "$cert" -noout -pubkey)" == "$(openssl pkey -in "$key" -pubout)" ]] \
    || die "the issued certificate does not match the private key"
  openssl x509 -in "$cert" -noout -checkend $(( LIFETIME_SECONDS - 86400 )) >/dev/null \
    || die "the issued certificate expires in less than 29 days"
  if openssl x509 -in "$cert" -noout -checkend $(( LIFETIME_SECONDS + 3600 )) >/dev/null; then
    die "the issued certificate is valid for more than 30 days"
  fi

  # The key goes from file to file, never through an argument or the terminal.
  {
    cat <<EOF
apiVersion: v1
kind: Config
current-context: $IDENTITY
clusters:
- name: alexandria
  cluster:
    server: $server
    certificate-authority-data: $cluster_ca
contexts:
- name: $IDENTITY
  context:
    cluster: alexandria
    user: $IDENTITY
users:
- name: $IDENTITY
  user:
EOF
    printf '    client-certificate-data: '
    base64 -w0 -- "$cert"
    printf '\n    client-key-data: '
    base64 -w0 -- "$key"
    printf '\n'
  } > "$config" || die "cannot write the kubeconfig"
  chmod 600 -- "$config" || die "cannot set the kubeconfig mode"
  mv -f -T -- "$config" "$target" || die "cannot install the kubeconfig: $out"

  local expiry
  expiry=$(openssl x509 -in "$cert" -noout -enddate) \
    || die "cannot read the certificate expiry"
  printf 'Wrote read-only kubeconfig: %s\n' "$target"
  printf 'Certificate expires: %s\n' "${expiry#notAfter=}"
}

main "$@"
