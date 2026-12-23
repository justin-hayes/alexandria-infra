#!/usr/bin/env bash
#
# Issue the private PostgreSQL CA and server certificate for db01.
# Run on the trusted control machine. Private keys must never be committed.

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

DEFAULT_NAME="postgres.infra.justinhayes.me"
DEFAULT_ADDRESS="192.168.0.15"
TMP_DIR=""
STAGING_DIR=""

cleanup() {
  if [[ -n "$STAGING_DIR" && -d "$STAGING_DIR" ]]; then
    rm -rf -- "$STAGING_DIR"
  fi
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
and symlinks are never overwritten, and private keys are never printed.
EOF
}

canonical_path() {
  realpath -m -- "$1"
}

resolve_outside_repo() {
  local label="$1" path="$2" resolved root
  resolved=$(canonical_path "$path") || die "cannot resolve $label: $path"
  root=$(canonical_path "$ROOT_DIR") || die "cannot resolve repository root"
  if [[ "$resolved" == "$root" || "$resolved" == "$root/"* ]]; then
    die "refusing to use $label inside the repository: $path"
  fi
  RESOLVED_PATH="$resolved"
}

validate_directory() {
  local label="$1" path="$2" owner mode
  [[ -d "$path" ]] || die "$label is not a directory: $path"
  owner=$(stat -c '%u' -- "$path") || die "cannot inspect $label: $path"
  [[ "$owner" == "$UID" ]] || die "$label is not owned by the current user: $path"
  mode=$(stat -c '%a' -- "$path") || die "cannot inspect $label: $path"
  (( (0$mode & 022) == 0 )) || die "$label permissions are too open: $path"
}

prepare_private_dir() {
  local label="$1" path="$2"
  if [[ -e "$path" || -L "$path" ]]; then
    validate_directory "$label" "$path"
  else
    (umask 077; mkdir -p -- "$path") || die "cannot create $label: $path"
    validate_directory "$label" "$path"
  fi
  chmod 700 -- "$path" || die "cannot restrict $label permissions: $path"
}

validate_regular_file() {
  local label="$1" path="$2" kind="$3" owner mode
  if [[ -L "$path" ]]; then
    die "refusing symlink for $label: $path"
  fi
  if [[ ! -e "$path" ]]; then
    die "$label not found: $path"
  fi
  [[ -f "$path" ]] || die "$label is not a regular file: $path"
  owner=$(stat -c '%u' -- "$path") || die "cannot inspect $label: $path"
  [[ "$owner" == "$UID" ]] || die "$label is not owned by the current user: $path"
  mode=$(stat -c '%a' -- "$path") || die "cannot inspect $label: $path"
  case "$kind" in
    private)
      (( (0$mode & 077) == 0 )) || die "$label permissions are too open: $path"
      ;;
    safe)
      (( (0$mode & 022) == 0 )) || die "$label permissions are too open: $path"
      ;;
  esac
}

ensure_targets_absent() {
  local target
  for target in "$@"; do
    if [[ -e "$target" || -L "$target" ]]; then
      die "refusing to overwrite existing file: $target"
    fi
  done
}

publish_pair() {
  local staged_first="$1" target_first="$2" staged_second="$3" target_second="$4"
  ln -T -- "$staged_first" "$target_first" 2>/dev/null \
    || die "refusing to overwrite existing file: $target_first"
  if ! ln -T -- "$staged_second" "$target_second" 2>/dev/null; then
    rm -f -- "$target_first"
    die "refusing to overwrite existing file: $target_second"
  fi
}

create_private_temp_dir() {
  local base="$1" label="$2" created
  created=$(mktemp -d "$base/.issue-postgresql-certificate.XXXXXX") \
    || die "cannot create $label"
  chmod 700 -- "$created" || die "cannot restrict $label permissions"
  printf '%s\n' "$created"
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
  require_command stat
  require_command mktemp

  resolve_outside_repo "output directory" "$out"
  local out_dir="$RESOLVED_PATH"
  local key="$out_dir/ca.key"
  local cert="$out_dir/ca.crt"
  ensure_targets_absent "$key" "$cert"
  prepare_private_dir "output directory" "$out_dir"

  umask 077
  STAGING_DIR=$(create_private_temp_dir "$out_dir" "staging directory")
  local staged_key="$STAGING_DIR/ca.key"
  local staged_cert="$STAGING_DIR/ca.crt"

  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 \
    -out "$staged_key" >/dev/null || die "failed to generate CA private key: $key"
  chmod 600 -- "$staged_key" || die "cannot set key mode: $key"

  openssl req -x509 -new -key "$staged_key" -out "$staged_cert" -days 3650 -sha256 \
    -subj "/CN=alexandria PostgreSQL CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" \
    >/dev/null || die "failed to create CA certificate: $cert"
  chmod 644 -- "$staged_cert" || die "cannot set certificate mode: $cert"

  ensure_targets_absent "$key" "$cert"
  publish_pair "$staged_key" "$key" "$staged_cert" "$cert"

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
  require_command stat
  require_command mktemp

  resolve_outside_repo "CA directory" "$ca_dir"
  local ca_root="$RESOLVED_PATH"
  resolve_outside_repo "output directory" "$out"
  local out_dir="$RESOLVED_PATH"

  validate_directory "CA directory" "$ca_root"
  local ca_key="$ca_root/ca.key"
  local ca_cert="$ca_root/ca.crt"
  local ca_serial="$ca_root/ca.srl"
  validate_regular_file "CA private key" "$ca_key" private
  validate_regular_file "CA certificate" "$ca_cert" safe
  if [[ -L "$ca_serial" || -e "$ca_serial" ]]; then
    validate_regular_file "CA serial" "$ca_serial" private
  fi

  local key="$out_dir/server.key"
  local cert="$out_dir/server.crt"
  ensure_targets_absent "$key" "$cert"
  prepare_private_dir "output directory" "$out_dir"

  umask 077
  TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/issue-postgresql-certificate.XXXXXX") \
    || die "cannot create temporary directory"
  chmod 700 -- "$TMP_DIR" || die "cannot restrict temporary directory permissions"
  STAGING_DIR=$(create_private_temp_dir "$out_dir" "staging directory")
  local staged_key="$STAGING_DIR/server.key"
  local staged_cert="$STAGING_DIR/server.crt"

  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 \
    -out "$staged_key" >/dev/null || die "failed to generate server private key: $key"
  chmod 600 -- "$staged_key" || die "cannot set key mode: $key"

  local csr="$TMP_DIR/server.csr"
  local ext="$TMP_DIR/server.ext"
  openssl req -new -key "$staged_key" -out "$csr" -subj "/CN=$name" \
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
    -CAcreateserial -CAserial "$ca_serial" \
    -out "$staged_cert" -days 365 -sha256 -extfile "$ext" \
    >/dev/null || die "failed to create server certificate: $cert"
  chmod 644 -- "$staged_cert" || die "cannot set certificate mode: $cert"
  if [[ -L "$ca_serial" || ! -f "$ca_serial" ]]; then
    die "CA serial is not a regular file: $ca_serial"
  fi
  chmod 600 -- "$ca_serial" || die "cannot set CA serial mode: $ca_serial"

  ensure_targets_absent "$key" "$cert"
  publish_pair "$staged_key" "$key" "$staged_cert" "$cert"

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
