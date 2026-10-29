#!/usr/bin/env bash
#
# Guided setup for the Bitwarden Secrets Manager runtime authority.
# Generated from the /wizard skill template.
#
# Everything above the "STAGES" marker is the wizard library: do not hand-edit
# it. Author the per-step stages below the marker.

set -euo pipefail

# --------------------------------------------------------------------------
# Wizard library: delightful, consistent UX, identical across every wizard.
# --------------------------------------------------------------------------

if [[ -t 1 ]] && command -v tput >/dev/null 2>&1 && [[ "$(tput colors 2>/dev/null || echo 0)" -ge 8 ]]; then
  BOLD=$(tput bold); DIM=$(tput dim); RESET=$(tput sgr0)
  BLUE=$(tput setaf 4); GREEN=$(tput setaf 2); YELLOW=$(tput setaf 3); RED=$(tput setaf 1)
else
  BOLD=""; DIM=""; RESET=""; BLUE=""; GREEN=""; YELLOW=""; RED=""
fi

TOTAL_STAGES=0
_STAGE_INDEX=0
ENV_FILE="${ENV_FILE:-.env}"
WRITTEN_ENV=()
WRITTEN_SECRET=()
SKIPPED=()

_clear() {
  [[ -t 1 ]] || return 0
  if command -v tput >/dev/null 2>&1; then tput clear; else printf '\033[2J\033[3J\033[H'; fi
}

banner() {
  _clear
  printf '\n%s%s  %s%s\n' "$BOLD" "$BLUE" "$1" "$RESET"
  printf '%s  %s stages%s\n\n' "$DIM" "$TOTAL_STAGES" "$RESET"
  printf '%s  You drive the browser; this wizard tells you exactly what to do and\n' "$DIM"
  printf '  captures the values you copy back. Stop any time with Ctrl-C and re-run\n'
  printf '  later, since it remembers values already saved.%s\n' "$RESET"
  pause "Ready to start?"
}

stage() {
  _clear
  _STAGE_INDEX=$((_STAGE_INDEX + 1))
  printf '\n%s%s> Stage %s/%s - %s%s\n' \
    "$BOLD" "$BLUE" "$_STAGE_INDEX" "$TOTAL_STAGES" "$1" "$RESET"
}

say()  { printf '  %s\n' "$1"; }
step() { printf '  %s*%s %s\n' "$BLUE" "$RESET" "$1"; }
note() { printf '  %s%s%s\n' "$DIM" "$1" "$RESET"; }
warn() { printf '  %sWARNING: %s%s\n' "$YELLOW" "$1" "$RESET"; }

open_url() {
  local url="$1"
  printf '  %sopening%s %s\n' "$GREEN" "$RESET" "$url"
  { if   command -v wslview     >/dev/null 2>&1; then wslview "$url"
    elif command -v explorer.exe >/dev/null 2>&1; then explorer.exe "$url"
    elif command -v xdg-open    >/dev/null 2>&1; then xdg-open "$url"
    elif command -v open        >/dev/null 2>&1; then open "$url"
    else warn "could not open a browser; visit it manually: $url"; fi
  } >/dev/null 2>&1 || warn "could not open a browser; visit it manually: $url"
}

pause() {
  printf '  %s%s%s ' "$DIM" "${1:-Press Enter to continue}" "$RESET"
  read -r _ || true
}

confirm() {
  local reply=""
  printf '  %s? %s [y/N] ' "$YELLOW" "$1"
  read -r reply || true
  [[ "$reply" =~ ^[Yy] ]]
}

finish() {
  _clear
  printf '\n%s%s  Setup complete%s\n' "$BOLD" "$GREEN" "$RESET"
  if (( ${#SKIPPED[@]} )); then
    printf '\n'; warn "still to do by hand:"
    for item in "${SKIPPED[@]}"; do note "  - $item"; done
  fi
  printf '\n'
}

# --------------------------------------------------------------------------
# STAGES: the Bitwarden runtime-secret authority procedure.
# --------------------------------------------------------------------------

TOTAL_STAGES=6
DRY_RUN=0
case "${1:-}" in
  "") ;;
  --dry-run) DRY_RUN=1 ;;
  --help|-h)
    printf 'Usage: %s [--dry-run]\n' "$0"
    printf '  --dry-run  walk every stage without opening a browser or writing files\n'
    exit 0
    ;;
  *)
    printf 'Unknown option: %s\n' "$1" >&2
    exit 2
    ;;
esac

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
VAULT_PATH="$ROOT_DIR/ansible/group_vars/all/bitwarden-vault.yml"
VAULT_RELATIVE="ansible/group_vars/all/bitwarden-vault.yml"
TMP_DIR=""

die() {
  printf '%sError:%s %s\n' "$RED" "$RESET" "$1" >&2
  exit 1
}

cleanup() {
  if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then
    rm -rf "$TMP_DIR"
  fi
}
trap cleanup EXIT

# Dry-run fixtures keep the prompt flow executable without creating secrets or
# requiring a Bitwarden account, Ansible Vault, or a browser.
pause() {
  if (( DRY_RUN )); then return 0; fi
  printf '  %s%s%s ' "$DIM" "${1:-Press Enter to continue}" "$RESET"
  read -r _ || true
}

confirm() {
  if (( DRY_RUN )); then return 0; fi
  local reply=""
  printf '  %s? %s [y/N] ' "$YELLOW" "$1"
  read -r reply || true
  [[ "$reply" =~ ^[Yy] ]]
}

open_url() {
  local url="$1"
  if (( DRY_RUN )); then
    note "dry-run: would open $url"
    return 0
  fi
  printf '  %sopening%s %s\n' "$GREEN" "$RESET" "$url"
  { if   command -v wslview     >/dev/null 2>&1; then wslview "$url"
    elif command -v explorer.exe >/dev/null 2>&1; then explorer.exe "$url"
    elif command -v xdg-open    >/dev/null 2>&1; then xdg-open "$url"
    elif command -v open        >/dev/null 2>&1; then open "$url"
    else warn "could not open a browser; visit it manually: $url"; fi
  } >/dev/null 2>&1 || warn "could not open a browser; visit it manually: $url"
}

ask_secret() {
  local key="$1" prompt="$2" input
  if (( DRY_RUN )); then
    case "$key" in
      PLATFORM_TOKEN) input="dry-run-platform-token" ;;
      MOUSEION_TOKEN) input="dry-run-mouseion-token" ;;
      VAULT_PASSWORD) input="dry-run-vault-password" ;;
      *) input="dry-run-secret" ;;
    esac
    printf -v "$key" '%s' "$input"
    return 0
  fi
  printf '  %s%s%s ' "$BOLD" "$prompt" "$RESET"
  read -rs input || true
  printf '\n'
  [[ -n "$input" ]] || die "$key cannot be empty"
  [[ "$input" != *$'\n'* && "$input" != *$'\r'* ]] || die "$key must be one line"
  printf -v "$key" '%s' "$input"
}

write_vault() {
  if (( DRY_RUN )); then
    note "dry-run: would write only encrypted Bitwarden tokens to $VAULT_RELATIVE"
    return 0
  fi

  ask_secret VAULT_PASSWORD "Ansible Vault password:"
  TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/alexandria-bitwarden-wizard.XXXXXX")
  chmod 700 "$TMP_DIR"
  local password_file="$TMP_DIR/vault-password"
  local plain_file="$TMP_DIR/bitwarden-vault.yml"
  local encrypted_file="$TMP_DIR/bitwarden-vault.yml.encrypted"
  local decrypted_file="$TMP_DIR/bitwarden-vault.decrypted.yml"

  umask 077
  printf '%s\n' "$VAULT_PASSWORD" > "$password_file"
  printf 'vault_bitwarden_platform_machine_account_token: |-\n  %s\n' \
    "$PLATFORM_TOKEN" > "$plain_file"
  printf 'vault_bitwarden_mouseion_machine_account_token: |-\n  %s\n' \
    "$MOUSEION_TOKEN" >> "$plain_file"

  ansible-vault encrypt --vault-password-file "$password_file" \
    --output "$encrypted_file" "$plain_file" >/dev/null \
    || die "Ansible Vault encryption failed"

  local first_line
  first_line=$(IFS= read -r line < "$encrypted_file" && printf '%s' "$line")
  [[ "$first_line" == \$ANSIBLE_VAULT\;* ]] || die "encrypted output did not look like an Ansible Vault"

  if [[ -e "$VAULT_PATH" ]] && ! confirm "Replace the existing Bitwarden vault with these tokens?"; then
    note "kept the existing Bitwarden vault"
    unset PLATFORM_TOKEN MOUSEION_TOKEN VAULT_PASSWORD
    return 0
  fi

  install -m 600 "$encrypted_file" "$VAULT_PATH"
  ansible-vault view --vault-password-file "$password_file" "$VAULT_PATH" \
    > "$decrypted_file" || die "could not decrypt the encrypted Bitwarden vault"
  grep -q '^vault_bitwarden_platform_machine_account_token:' "$decrypted_file" \
    || die "could not validate the encrypted Bitwarden vault"
  grep -q '^vault_bitwarden_mouseion_machine_account_token:' "$decrypted_file" \
    || die "could not validate the encrypted Bitwarden vault"

  rm -f "$decrypted_file"
  unset PLATFORM_TOKEN MOUSEION_TOKEN VAULT_PASSWORD
  note "installed encrypted Bitwarden inputs at $VAULT_RELATIVE"
}

banner "Bitwarden runtime authority setup"

stage "Prerequisites and secret boundary"
say "This wizard creates the two Bitwarden projects and machine accounts, then stores their access tokens in a dedicated encrypted Ansible Vault."
open_url "https://bitwarden.com/help/machine-accounts/"
step "Use Bitwarden Secrets Manager, not the personal Password Manager vault."
step "Run this from the alexandria-infra checkout on the trusted control machine."
if (( DRY_RUN )); then
  note "dry-run: local tools, vault state, and Git ignore rules are not checked"
else
  command -v ansible-vault >/dev/null 2>&1 || die "missing required command: ansible-vault"
  [[ -d "$ROOT_DIR/ansible/group_vars/all" ]] || die "run this wizard from the repository checkout"
  git -C "$ROOT_DIR" check-ignore -q "$VAULT_RELATIVE" || \
    die "$VAULT_RELATIVE is not ignored; refusing to create a secret file"
  if [[ -e "$VAULT_PATH" ]]; then
    local_first_line=$(IFS= read -r line < "$VAULT_PATH" && printf '%s' "$line")
    [[ "$local_first_line" == \$ANSIBLE_VAULT\;* ]] || \
      die "$VAULT_PATH exists but is not an Ansible Vault file"
  fi
fi

stage "Create or verify projects and canaries"
say "Open Secrets Manager and create exactly these two projects: alexandria-platform and mouseion."
open_url "https://vault.bitwarden.eu/#/sm"
step "Confirm the personal Password Manager vault is not being used for runtime values."
step "Create or verify the alexandria-platform project and the mouseion project."
step "Create one harmless canary in each project using the remote-name shape <namespace>.<target-secret>.<key>."
step "Use platform.canary.value and mouseion.canary.value for the canary names; do not copy their values into Git or this wizard."
pause "After both projects and canaries exist, continue:"

stage "Create the platform machine account"
say "Create a read-only machine account for platform reconciliation."
open_url "https://bitwarden.com/help/machine-accounts/"
step "From the New menu, create the machine account alexandria-platform."
step "Add only the alexandria-platform project with Can read permission. Do not add mouseion."
step "Add your operator identity to the machine account so you can create its token."
step "Open Access tokens, create alexandria-platform-bootstrap, and set a 90-day expiry."
pause "After the token is displayed, continue without closing its one-time reveal:"
ask_secret PLATFORM_TOKEN "Paste the alexandria-platform access token:"

stage "Create the Mouseion machine account"
say "Create a separate read-only machine account for Mouseion runtime values."
open_url "https://bitwarden.com/help/machine-accounts/"
step "From the New menu, create the machine account mouseion."
step "Add only the mouseion project with Can read permission. Do not add alexandria-platform."
step "Add your operator identity to the machine account so you can create its token."
step "Open Access tokens, create mouseion-runtime, and set a 90-day expiry."
pause "After the token is displayed, continue without closing its one-time reveal:"
ask_secret MOUSEION_TOKEN "Paste the mouseion access token:"

stage "Encrypt the Ansible Vault inputs"
say "The tokens will be written to a dedicated encrypted vault file; the existing GitHub runner vault is never modified."
step "The plaintext temporary file and vault-password file are removed when this run exits."
step "The encrypted file is replaced only after encryption succeeds."
write_vault

stage "Verify recovery and rotation handoff"
say "Complete these operator checks before marking #58 complete."
step "Confirm the two machine accounts have no cross-project assignment and both canaries are present."
step "Confirm the vault file begins with an Ansible Vault header and is ignored by Git."
step "Confirm the Bitwarden Config-tab organization, project, API-server, and identity-server identifiers match docs/bitwarden/runtime-authority.md; do not record tokens in notes."
step "Follow the 90-day rotation in docs/bitwarden/runtime-authority.md: create and verify the new token, update the encrypted vault, reconcile consumers, then revoke the old token."
step "Run a recovery exercise from the trusted control machine using the vault passphrase and the retained non-secret inputs; do not create a second runtime-value export."
note "The wizard does not install External Secrets or materialize Kubernetes Secrets. Those are later platform work."

finish
