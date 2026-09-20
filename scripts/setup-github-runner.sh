#!/usr/bin/env bash
#
# Guided setup for the Logotheke GitHub App, runner group, and Ansible Vault.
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
  printf '\n%s%s▸ Stage %s/%s · %s%s\n' \
    "$BOLD" "$BLUE" "$_STAGE_INDEX" "$TOTAL_STAGES" "$1" "$RESET"
}

say()  { printf '  %s\n' "$1"; }
step() { printf '  %s•%s %s\n' "$BLUE" "$RESET" "$1"; }
note() { printf '  %s%s%s\n' "$DIM" "$1" "$RESET"; }
warn() { printf '  %s⚠ %s%s\n' "$YELLOW" "$1" "$RESET"; }

open_url() {
  local url="$1"
  printf '  %s↗ opening%s %s\n' "$GREEN" "$RESET" "$url"
  { if   command -v wslview     >/dev/null 2>&1; then wslview "$url"
    elif command -v explorer.exe >/dev/null 2>&1; then explorer.exe "$url"
    elif command -v xdg-open    >/dev/null 2>&1; then xdg-open "$url"
    elif command -v open        >/dev/null 2>&1; then open "$url"
    else warn "couldn't open a browser; visit it manually: $url"; fi
  } >/dev/null 2>&1 || warn "couldn't open a browser, so visit it manually: $url"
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

_existing() {
  [[ -f "$ENV_FILE" ]] || return 1
  local line; line=$(grep -E "^${1}=" "$ENV_FILE" | tail -n1) || return 1
  printf '%s' "${line#*=}"
}

ask() {
  local key="$1" prompt="$2" current input
  current=$(_existing "$key" || true)
  if [[ -n "$current" ]]; then
    printf '  %s%s%s %s[Enter keeps current]%s ' "$BOLD" "$prompt" "$RESET" "$DIM" "$RESET"
  else
    printf '  %s%s%s ' "$BOLD" "$prompt" "$RESET"
  fi
  read -r input || true
  [[ -z "$input" && -n "$current" ]] && input="$current"
  printf -v "$key" '%s' "$input"
}

ask_secret() {
  local key="$1" prompt="$2" current input
  current=$(_existing "$key" || true)
  if [[ -n "$current" ]]; then
    printf '  %s%s%s %s[Enter keeps current]%s ' "$BOLD" "$prompt" "$RESET" "$DIM" "$RESET"
  else
    printf '  %s%s%s ' "$BOLD" "$prompt" "$RESET"
  fi
  read -rs input || true
  printf '\n'
  [[ -z "$input" && -n "$current" ]] && input="$current"
  printf -v "$key" '%s' "$input"
}

write_env() {
  local key="$1" value="$2" tmp
  touch "$ENV_FILE"
  tmp=$(mktemp)
  grep -vE "^${key}=" "$ENV_FILE" > "$tmp" || true
  printf '%s=%s\n' "$key" "$value" >> "$tmp"
  mv "$tmp" "$ENV_FILE"
  WRITTEN_ENV+=("$key")
  printf '  %s✓ wrote%s %s → %s\n' "$GREEN" "$RESET" "$key" "$ENV_FILE"
}

set_secret() {
  local name="$1" value="$2"
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    if printf '%s' "$value" | gh secret set "$name" >/dev/null 2>&1; then
      WRITTEN_SECRET+=("$name")
      printf '  %s✓ set%s GitHub secret %s\n' "$GREEN" "$RESET" "$name"
      return
    fi
  fi
  SKIPPED+=("GitHub secret $name (set it manually: gh secret set $name)")
  warn "skipped GitHub secret $name: gh not ready; set it later"
}

set_var() {
  local name="$1" value="$2"
  if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
    if gh variable set "$name" --body "$value" >/dev/null 2>&1; then
      printf '  %s✓ set%s GitHub variable %s\n' "$GREEN" "$RESET" "$name"
      return
    fi
  fi
  SKIPPED+=("GitHub variable $name")
  warn "skipped GitHub variable $name, gh not ready; set it later"
}

finish() {
  _clear
  printf '\n%s%s  ✓ Setup complete%s\n' "$BOLD" "$GREEN" "$RESET"
  (( ${#WRITTEN_ENV[@]} ))    && note "wrote ${#WRITTEN_ENV[@]} value(s) to $ENV_FILE: ${WRITTEN_ENV[*]}"
  (( ${#WRITTEN_SECRET[@]} )) && note "set ${#WRITTEN_SECRET[@]} GitHub secret(s): ${WRITTEN_SECRET[*]}"
  if (( ${#SKIPPED[@]} )); then
    printf '\n'; warn "still to do by hand:"
    for s in "${SKIPPED[@]}"; do note "  - $s"; done
  fi
  printf '\n'
}

# --------------------------------------------------------------------------
# STAGES: the Logotheke runner setup procedure.
# --------------------------------------------------------------------------

TOTAL_STAGES=7
DRY_RUN=0
case "${1:-}" in
  "") ;;
  --dry-run) DRY_RUN=1 ;;
  --help|-h)
    printf 'Usage: %s [--dry-run]\n' "$0"
    printf '  --dry-run  walk every prompt without opening a browser or changing files\n'
    exit 0
    ;;
  *)
    printf 'Unknown option: %s\n' "$1" >&2
    exit 2
    ;;
esac

ROOT_DIR=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
VAULT_PATH="$ROOT_DIR/ansible/group_vars/all/vault.yml"
ORG="Logotheke"
RUNNER_GROUP="homelab-ci"
if (( DRY_RUN )); then
  TMP_DIR=""
  PLAIN_VAULT=""
  ENCRYPTED_VAULT=""
  CI_KEY_PATH=""
else
  TMP_DIR=$(mktemp -d "${TMPDIR:-/tmp}/alexandria-runner-wizard.XXXXXX")
  PLAIN_VAULT="$TMP_DIR/vault.yml"
  ENCRYPTED_VAULT="$TMP_DIR/vault.yml.encrypted"
  CI_KEY_PATH="$TMP_DIR/controller_ed25519"
  trap 'rm -rf "$TMP_DIR"' EXIT
fi

die() {
  printf '%sError:%s %s\n' "$RED" "$RESET" "$1" >&2
  exit 1
}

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
  printf '  %s↗ opening%s %s\n' "$GREEN" "$RESET" "$url"
  { if   command -v wslview     >/dev/null 2>&1; then wslview "$url"
    elif command -v explorer.exe >/dev/null 2>&1; then explorer.exe "$url"
    elif command -v xdg-open    >/dev/null 2>&1; then xdg-open "$url"
    elif command -v open        >/dev/null 2>&1; then open "$url"
    else warn "couldn't open a browser; visit it manually: $url"; fi
  } >/dev/null 2>&1 || warn "couldn't open a browser, so visit it manually: $url"
}

ask() {
  local key="$1" prompt="$2" current input
  if (( DRY_RUN )); then
    case "$key" in
      APP_SLUG) input="logotheke-ci" ;;
      APP_ID) input="123456" ;;
      APP_INSTALLATION_ID) input="12345678" ;;
      APP_KEY_PATH) input="$TMP_DIR/app.pem" ;;
      REPOSITORIES) input="private-repo" ;;
      CONTROLLER_HOST_KEY) input="[192.168.0.14]:22 ssh-ed25519 AAAA-dry-run" ;;
      *) input="dry-run" ;;
    esac
    printf -v "$key" '%s' "$input"
    return 0
  fi
  current=$(_existing "$key" || true)
  if [[ -n "$current" ]]; then
    printf '  %s%s%s %s[Enter keeps current]%s ' "$BOLD" "$prompt" "$RESET" "$DIM" "$RESET"
  else
    printf '  %s%s%s ' "$BOLD" "$prompt" "$RESET"
  fi
  read -r input || true
  [[ -z "$input" && -n "$current" ]] && input="$current"
  printf -v "$key" '%s' "$input"
}

ask_secret() {
  local key="$1"
  if (( DRY_RUN )); then
    printf -v "$key" '%s' "dry-run-vault-password"
    return 0
  fi
  local input
  printf '  %s%s%s ' "$BOLD" "Vault password:" "$RESET"
  read -rs input || true
  printf '\n'
  printf -v "$key" '%s' "$input"
}

validate_id() {
  [[ "$2" =~ ^[0-9]+$ ]] || die "$1 must be a numeric GitHub identifier"
}

reconcile_runner_group() {
  local repo_names=() repo repo_id repo_ids_csv="" group_id response
  IFS=',' read -r -a repo_names <<< "$REPOSITORIES"
  ((${#repo_names[@]} > 0)) || die "at least one private repository is required"

  for repo in "${repo_names[@]}"; do
    repo="${repo#"${repo%%[![:space:]]*}"}"
    repo="${repo%"${repo##*[![:space:]]}"}"
    [[ "$repo" =~ ^[A-Za-z0-9_.-]+$ ]] || die "invalid repository name: $repo"
    if (( DRY_RUN )); then
      repo_id="12345"
    else
      repo_id=$(gh api "repos/$ORG/$repo" --jq 'if .private == true then .id else empty end') || die "could not read $ORG/$repo"
      [[ -n "$repo_id" ]] || die "$ORG/$repo is not private; refusing to add it to $RUNNER_GROUP"
    fi
    [[ "$repo_id" =~ ^[0-9]+$ ]] || die "invalid repository identifier returned for $repo"
    [[ -z "$repo_ids_csv" ]] || repo_ids_csv+=","
    repo_ids_csv+="$repo_id"
  done

  if (( DRY_RUN )); then
    RUNNER_GROUP_ID="67890"
    note "dry-run: would create or update $RUNNER_GROUP with selected private repositories"
    return 0
  fi

  group_id=$(gh api "orgs/$ORG/actions/runner-groups?per_page=100" \
    --paginate --slurp \
    --jq 'first(.[].runner_groups[] | select(.name == "homelab-ci") | .id) // empty')
  response=$(printf '{"name":"%s","visibility":"selected","selected_repository_ids":[%s]}' \
    "$RUNNER_GROUP" "$repo_ids_csv")
  if [[ -n "$group_id" ]]; then
    gh api --method PATCH "orgs/$ORG/actions/runner-groups/$group_id" --input - <<< "$response" >/dev/null \
      || die "could not reconcile the $RUNNER_GROUP runner group"
    RUNNER_GROUP_ID="$group_id"
    note "updated existing $RUNNER_GROUP runner group $RUNNER_GROUP_ID"
  else
    RUNNER_GROUP_ID=$(gh api --method POST "orgs/$ORG/actions/runner-groups" --input - <<< "$response" --jq .id) \
      || die "could not create the $RUNNER_GROUP runner group"
    note "created $RUNNER_GROUP runner group $RUNNER_GROUP_ID"
  fi
}

write_vault() {
  if (( DRY_RUN )); then
    note "dry-run: would encrypt the generated vault and remove its plaintext temporary file"
    return 0
  fi
  if [[ -e "$VAULT_PATH" ]]; then
    local first_line line
    first_line=$(IFS= read -r line < "$VAULT_PATH" && printf '%s' "$line")
    [[ "$first_line" == \$ANSIBLE_VAULT\;* ]] || die "$VAULT_PATH exists but is not an Ansible Vault file"
    if ! confirm "Replace the existing encrypted vault with these values?"; then
      note "kept the existing encrypted vault"
      return 0
    fi
  fi

  {
    printf 'vault_github_app_id: "%s"\n' "$APP_ID"
    printf 'vault_github_installation_id: "%s"\n' "$APP_INSTALLATION_ID"
    printf 'vault_github_runner_group_id: "%s"\n' "$RUNNER_GROUP_ID"
    printf 'vault_github_app_private_key: |\n'
    while IFS= read -r line; do printf '  %s\n' "$line"; done <<< "$APP_PRIVATE_KEY"
    printf 'vault_ci_jit_ssh_private_key: |\n'
    while IFS= read -r line; do printf '  %s\n' "$line"; done <<< "$CI_SSH_PRIVATE_KEY"
    printf 'vault_ci_jit_ssh_public_key: %s\n' "$CI_SSH_PUBLIC_KEY"
    printf 'vault_ci_jit_controller_host_key: "%s"\n' "$CONTROLLER_HOST_KEY"
  } > "$PLAIN_VAULT"
  chmod 600 "$PLAIN_VAULT"

  ansible-vault encrypt --output "$ENCRYPTED_VAULT" "$PLAIN_VAULT" >/dev/null
  [[ -s "$ENCRYPTED_VAULT" ]] || die "ansible-vault did not create an encrypted output"
  install -m 600 "$ENCRYPTED_VAULT" "$VAULT_PATH"
  WRITTEN_ENV+=("$VAULT_PATH (encrypted)")
  note "installed encrypted Ansible Vault at $VAULT_PATH"
}

banner "Logotheke runner setup"

stage "Prerequisites and recovery"
say "This checks the local tools and the GitHub permission needed to reconcile runner groups."
if (( DRY_RUN )); then
  note "dry-run: GitHub credentials and local files are not required"
else
  for command_name in gh ansible-vault ssh-keygen openssl; do
    command -v "$command_name" >/dev/null 2>&1 || die "missing required command: $command_name"
  done
  gh auth status >/dev/null 2>&1 || die "authenticate first with gh auth login"
  gh api "orgs/$ORG" --jq .login >/dev/null || die "the authenticated account cannot access the $ORG organization"
  gh api "orgs/$ORG/actions/runner-groups?per_page=1" >/dev/null || \
    die "runner-group administration is unavailable; run: gh auth refresh -h github.com -s admin:org"
  [[ -d "$ROOT_DIR/ansible/group_vars/all" ]] || die "run this wizard from the repository checkout"
  git -C "$ROOT_DIR" check-ignore -q ansible/group_vars/all/vault.yml || \
    die "ansible/group_vars/all/vault.yml is not ignored; refusing to create a secret file"
  note "If interrupted, rerun this wizard. Existing GitHub resources are verified or updated, and the current encrypted vault is left in place until replacement succeeds."
fi

stage "Create or verify the GitHub App"
say "The App is the only durable GitHub credential used by services01."
open_url "https://github.com/organizations/$ORG/settings/apps/new"
step "Create or open the Logotheke App and set only the organization permission: Self-hosted runners: write. Leave repository permissions at No access."
step "If the App already exists, verify those permissions instead of creating another App."
step "In the App settings, choose Private keys, click Generate a private key, and save the downloaded PEM file locally."
pause "After saving the App, continue:"
ask APP_SLUG "GitHub App slug (the final URL segment):"
[[ "$APP_SLUG" =~ ^[A-Za-z0-9-]+$ ]] || die "App slug may contain only letters, numbers, and hyphens"
ask APP_ID "GitHub App ID (from the App settings page):"
validate_id "App ID" "$APP_ID"

stage "Install the App and capture its identifier"
say "Install the verified App into Logotheke; do not grant it access to repositories."
open_url "https://github.com/apps/$APP_SLUG/installations/new"
step "Choose only the Logotheke organization. Choose selected repositories only if GitHub requires a repository selection; the runner group remains the scheduling boundary."
pause "After installing the App, continue:"
ask APP_INSTALLATION_ID "App installation ID (from the installation URL or App settings):"
validate_id "Installation ID" "$APP_INSTALLATION_ID"
ask APP_KEY_PATH "Path to the downloaded App private-key PEM file:"
APP_KEY_PATH="${APP_KEY_PATH/#\~/$HOME}"
if (( DRY_RUN )); then
  APP_PRIVATE_KEY="dry-run-app-private-key"
else
  [[ -r "$APP_KEY_PATH" ]] || die "cannot read the downloaded App key: $APP_KEY_PATH"
  openssl pkey -in "$APP_KEY_PATH" -noout >/dev/null 2>&1 || die "the App key is not a readable PEM private key"
  APP_PRIVATE_KEY=$(< "$APP_KEY_PATH")
fi

stage "Create or reconcile the runner group"
say "The wizard makes homelab-ci visible only to selected private repositories and captures its numeric ID."
step "Enter repository names in Logotheke, separated by commas. The wizard rejects public repositories and updates an existing group instead of creating a duplicate."
ask REPOSITORIES "Private repository names (comma-separated):"
reconcile_runner_group

stage "Create the independently revocable CI key"
say "This key is separate from the GitHub App and is the only credential copied to ci01."
if (( DRY_RUN )); then
  CI_SSH_PRIVATE_KEY="dry-run-ci-private-key"
  CI_SSH_PUBLIC_KEY="ssh-ed25519 AAAA-dry-run ci01-jit"
  note "dry-run: would generate an ed25519 key without a passphrase"
else
  ssh-keygen -q -t ed25519 -C ci01-jit -f "$CI_KEY_PATH" -N "" >/dev/null
  CI_SSH_PRIVATE_KEY=$(< "$CI_KEY_PATH")
  CI_SSH_PUBLIC_KEY=$(< "$CI_KEY_PATH.pub")
fi
step "On services01, run: sudo cat /etc/ssh/ssh_host_ed25519_key.pub"
step "Copy it in known_hosts format, for example: [192.168.0.14]:22 ssh-ed25519 AAAA..."
ask CONTROLLER_HOST_KEY "Pinned services01 host-key line:"
if (( DRY_RUN )); then
  [[ "$CONTROLLER_HOST_KEY" == *ssh-ed25519* ]] || die "the dry-run host key fixture is invalid"
else
  [[ "$CONTROLLER_HOST_KEY" =~ ^\[192\.168\.0\.14\]:22[[:space:]]ssh-ed25519[[:space:]][A-Za-z0-9+/]+={0,2}([[:space:]].*)?$ ]] || \
    die "use the known_hosts form [192.168.0.14]:22 ssh-ed25519 BASE64_KEY"
  ssh-keygen -lf <(printf '%s\n' "${CONTROLLER_HOST_KEY#\[192.168.0.14\]:22 }") >/dev/null 2>&1 || \
    die "the services01 host key is not a valid ssh-ed25519 public key"
fi

stage "Encrypt the Ansible Vault"
say "The generated file contains the App key, IDs, CI key pair, and pinned services01 host key. Plaintext is held only in a temporary directory."
write_vault

stage "Validate and hand off"
if (( DRY_RUN )); then
  say "Dry-run completed without opening a browser, calling GitHub, writing the vault, or generating keys."
  note "The prompt flow captured App ID, installation ID, runner-group ID, App key, CI key pair, and host key inputs."
else
  [[ "$(IFS= read -r line < "$VAULT_PATH" && printf '%s' "$line")" == \$ANSIBLE_VAULT\;* ]] || die "vault validation failed"
  note "The encrypted vault is ignored by git. Run the playbook with: ansible-playbook -i ansible/inventory.yml --ask-vault-pass ansible/playbooks/site.yml"
  note "After applying, verify as runner: sudo -u runner /usr/local/bin/request-jit-config"
  note "To rotate the CI boundary, rerun this wizard with a new key; to rotate the App key, download a replacement before replacing the vault."
fi

finish
