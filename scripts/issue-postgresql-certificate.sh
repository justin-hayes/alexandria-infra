#!/usr/bin/env bash
#
# Issue the private PostgreSQL CA and server certificate for db01.
# Run on the trusted control machine. Private keys must never be committed.

set -euo pipefail

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
DEFAULT_NAME="postgres.infra.justinhayes.me"
DEFAULT_ADDRESS="192.168.0.15"
TMP_DIR=""

die() {
  printf 'Error: %s\n' "$1" >&2
  exit 1
}

cleanup() {
  if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
    rm -rf -- "$TMP_DIR"
  fi
}
trap cleanup EXIT

usage() {
  cat <<'EOF'
Usage:
  issue-postgresql-certificate.sh init-ca --out DIR
  issue-postgresql-certificate.sh issue --ca-dir DIR --out DIR [--name NAME] [--address ADDRESS]

Create the private PostgreSQL CA and its server certificate on the trusted
control machine.

init-ca:
  Creates an EC P-256 CA valid for 10 years with CA:TRUE, keyCertSign, and
  cRLSign.
    DIR/ca.key   CA private key, mode 0600
    DIR/ca.crt   public CA certificate

issue:
  Creates an EC P-256 server key and a 365-day certificate with CA:FALSE,
  digitalSignature, serverAuth, and DNS and IP Subject Alternative Names.
    DIR/server.key   server private key, mode 0600
    DIR/server.crt   server certificate
  The CA serial is kept in CA_DIR/ca.srl.

Defaults:
  --name     postgres.infra.justinhayes.me
  --address  192.168.0.15

Output and CA directories inside the repository are refused, existing files
are never overwritten, and private keys are never printed.
EOF
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || die "missing required command: $1"
}

canonical_path() {
  realpath -m -- "$1" || die "cannot resolve path: $1"
}

ensure_outside_repo() {
  local label="$1" path="$2"
  local resolved root
  resolved=$(canonical_path "$path")
  root=$(canonical_path "$ROOT_DIR")
  if [[ "$resolved" == "$root" || "$resolved" == "$root/"* ]]; then
    die "refusing to use $label inside the repository: $path"
  fi
}

prepare_dir() {
  local label="$1" path="$2"
  ensure_outside_repo "$label" "$path"
  if [[ -e "$path" && ! -d "$path" ]]; then
    die "$label is not a directory: $path"
  fi
  if [[ ! -d "$path" ]]; then
    (umask 077; mkdir -p -- "$path") || die "cannot create $label: $path"
  fi
  chmod 700 -- "$path" || die "cannot restrict $label permissions: $path"
}

ensure_targets_absent() {
  local target
  for target in "$@"; do
    if [[ -e "$target" || -L "$target" ]]; then
      die "refusing to overwrite existing file: $target"
    fi
  done
}

command_init_ca() {
  local out=""
  while (( $# )); do
    case "$1" in
      --out)
        (( $# >= 2 )) || die "--out requires a directory"
        out="$2"
        shift 2
        ;;
      --help|-h)
        usage
        exit 0
        ;;
      *)
        die "unknown option for init-ca: $1"
        ;;
    esac
  done
  [[ -n "$out" ]] || die "init-ca requires --out DIR"

  require_command openssl
  require_command realpath

  ensure_outside_repo "output directory" "$out"
  local key="$out/ca.key"
  local cert="$out/ca.crt"
  ensure_targets_absent "$key" "$cert"
  prepare_dir "output directory" "$out"

  umask 077
  TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/issue-postgresql-certificate.XXXXXX")
  chmod 700 "$TMP_DIR"

  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 \
    -out "$key" >/dev/null || die "failed to generate CA private key: $key"
  chmod 600 -- "$key" || die "cannot set key mode: $key"

  openssl req -x509 -new -key "$key" -out "$cert" -days 3650 -sha256 \
    -subj "/CN=alexandria PostgreSQL CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" \
    >/dev/null || die "failed to create CA certificate: $cert"
  chmod 644 -- "$cert" || die "cannot set certificate mode: $cert"

  printf 'Created CA private key: %s\n' "$key"
  printf 'Created CA certificate: %s\n' "$cert"
}

command_issue() {
  local ca_dir="" out="" name="$DEFAULT_NAME" address="$DEFAULT_ADDRESS"
  while (( $# )); do
    case "$1" in
      --ca-dir)
        (( $# >= 2 )) || die "--ca-dir requires a directory"
        ca_dir="$2"
        shift 2
        ;;
      --out)
        (( $# >= 2 )) || die "--out requires a directory"
        out="$2"
        shift 2
        ;;
      --name)
        (( $# >= 2 )) || die "--name requires a value"
        name="$2"
        shift 2
        ;;
      --address)
        (( $# >= 2 )) || die "--address requires a value"
        address="$2"
        shift 2
        ;;
      --help|-h)
        usage
        exit 0
        ;;
      *)
        die "unknown option for issue: $1"
        ;;
    esac
  done
  [[ -n "$ca_dir" ]] || die "issue requires --ca-dir DIR"
  [[ -n "$out" ]] || die "issue requires --out DIR"

  require_command openssl
  require_command realpath

  ensure_outside_repo "CA directory" "$ca_dir"
  ensure_outside_repo "output directory" "$out"

  local ca_key="$ca_dir/ca.key"
  local ca_cert="$ca_dir/ca.crt"
  [[ -f "$ca_key" ]] || die "CA private key not found: $ca_key"
  [[ -f "$ca_cert" ]] || die "CA certificate not found: $ca_cert"

  local key="$out/server.key"
  local cert="$out/server.crt"
  ensure_targets_absent "$key" "$cert"
  prepare_dir "output directory" "$out"

  umask 077
  TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/issue-postgresql-certificate.XXXXXX")
  chmod 700 "$TMP_DIR"

  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 \
    -out "$key" >/dev/null || die "failed to generate server private key: $key"
  chmod 600 -- "$key" || die "cannot set key mode: $key"

  local csr="$TMP_DIR/server.csr"
  local ext="$TMP_DIR/server.ext"
  openssl req -new -key "$key" -out "$csr" -subj "/CN=$name" \
    >/dev/null || die "failed to create server certificate request"
  cat > "$ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:$name,IP:$address
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
EOF

  openssl x509 -req -in "$csr" -CA "$ca_cert" -CAkey "$ca_key" \
    -CAcreateserial -CAserial "$ca_dir/ca.srl" \
    -out "$cert" -days 365 -sha256 -extfile "$ext" \
    >/dev/null || die "failed to create server certificate: $cert"
  chmod 644 -- "$cert" || die "cannot set certificate mode: $cert"
  chmod 600 -- "$ca_dir/ca.srl" 2>/dev/null || true

  printf 'Created server private key: %s\n' "$key"
  printf 'Created server certificate: %s\n' "$cert"
}

subcommand="${1:-}"
case "$subcommand" in
  init-ca)
    shift
    command_init_ca "$@"
    ;;
  issue)
    shift
    command_issue "$@"
    ;;
  --help|-h)
    usage
    exit 0
    ;;
  "")
    usage >&2
    exit 2
    ;;
  *)
    printf 'Error: unknown subcommand: %s\n' "$subcommand" >&2
    usage >&2
    exit 2
    ;;
esac
