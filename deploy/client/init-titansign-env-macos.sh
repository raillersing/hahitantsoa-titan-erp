#!/usr/bin/env bash
# Safely initialize TitanSign key and feature flags in .env.client:
#  - Never prints secret values.
#  - Preserves any existing valid TITANSIGN_EVIDENCE_WRAPPING_KEY or TITANSIGN_EVIDENCE_KEYRING_JSON.
#  - Refuses duplicate keys or ambiguous dual configuration (WRAPPING_KEY + KEYRING_JSON).
#  - Updates keys in place atomically (mode 0600); never appends duplicate lines.
#  - Enforces Remote Signing and PAdES remain OFF.
set -Eeuo pipefail

ENV_FILE="${1:-}"
ENABLE_FLAGS="0"
shift || true
while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --enable-native-flags) ENABLE_FLAGS="1"; shift ;;
    *) echo "Usage: $0 <path-to-.env.client> [--enable-native-flags]" >&2; exit 2 ;;
  esac
done

[[ -n "$ENV_FILE" && -f "$ENV_FILE" && ! -L "$ENV_FILE" ]] || {
  echo "Usage: $0 <path-to-.env.client> [--enable-native-flags]" >&2
  exit 2
}

count_key() {
  local key="$1"
  awk -F= -v k="$key" '$1 == k { c++ } END { print c + 0 }' "$ENV_FILE"
}

read_val() {
  local key="$1"
  awk -F= -v k="$key" '$1 == k { print substr($0, length(k) + 2); exit }' "$ENV_FILE"
}

trimmed_len() {
  local val="$1"
  printf '%s' "$val" | awk '{ gsub(/^[ \t\r\n]+|[ \t\r\n]+$/, ""); printf "%d", length($0) }'
}

set_env_key() {
  local key="$1" value="$2"
  local dir tmp
  dir="$(dirname "$ENV_FILE")"
  tmp="$(mktemp "$dir/.env.update.XXXXXX")"
  chmod 600 "$tmp"
  awk -F= -v k="$key" -v v="$value" '
    BEGIN { found = 0 }
    $1 == k {
      if (!found) { print k "=" v; found = 1 }
      next
    }
    { print }
    END { if (!found) print k "=" v }
  ' "$ENV_FILE" > "$tmp"
  mv -f "$tmp" "$ENV_FILE"
}

# 1. Fail closed on duplicate key declarations.
for k in \
  TITANSIGN_EVIDENCE_WRAPPING_KEY \
  TITANSIGN_EVIDENCE_KEYRING_JSON \
  TITANSIGN_EVIDENCE_ACTIVE_KEY_REF \
  TITANSIGN_SCHEMA \
  TITANSIGN_ENABLED \
  TITANSIGN_EMPLOYEE_CAPTURE_ENABLED \
  TITANSIGN_PAPER_SCAN_ENABLED \
  TITANSIGN_OPERATIONAL_FREEZE_ENABLED \
  TITANSIGN_REMOTE_SIGNING_ENABLED \
  TITANSIGN_PADES_SEAL_ENABLED \
  TITANSIGN_PADES_SEAL_REQUIRED \
  INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED \
  PRECONFIRMATION_REVISION_ENABLED; do
  if [[ "$(count_key "$k")" -gt 1 ]]; then
    echo "ERREUR : clé dupliquée détectée dans $ENV_FILE : $k" >&2
    exit 1
  fi
done

raw_single="$(read_val TITANSIGN_EVIDENCE_WRAPPING_KEY || true)"
raw_keyring="$(read_val TITANSIGN_EVIDENCE_KEYRING_JSON || true)"
has_single="false"
has_keyring="false"
[[ "$(trimmed_len "$raw_single")" -gt 0 ]] && has_single="true"
[[ "$(trimmed_len "$raw_keyring")" -gt 0 ]] && has_keyring="true"

# 2. Refuse ambiguous dual configuration (matches backend/apps/signatures/local_keyring.py).
if [[ "$has_single" == "true" && "$has_keyring" == "true" ]]; then
  echo "ERREUR : configuration ambiguë — TITANSIGN_EVIDENCE_WRAPPING_KEY et TITANSIGN_EVIDENCE_KEYRING_JSON sont toutes deux renseignées." >&2
  exit 1
fi

# 3. Preserve existing key or generate a 64-hex-char single seed (>= 32 chars required).
if [[ "$has_keyring" == "true" ]]; then
  echo "OK : TITANSIGN_EVIDENCE_KEYRING_JSON existant conservé (non modifié)."
elif [[ "$has_single" == "true" ]]; then
  if [[ "$(trimmed_len "$raw_single")" -lt 32 ]]; then
    echo "ERREUR : TITANSIGN_EVIDENCE_WRAPPING_KEY existante invalide (< 32 caractères). Ne pas écraser automatiquement." >&2
    exit 1
  fi
  echo "OK : TITANSIGN_EVIDENCE_WRAPPING_KEY existante conservée (non modifiée)."
else
  new_key="$(openssl rand -hex 32)"
  set_env_key TITANSIGN_EVIDENCE_WRAPPING_KEY "$new_key"
  echo "OK : nouvelle TITANSIGN_EVIDENCE_WRAPPING_KEY générée (64 caractères hex, valeur non affichée)."
fi

# 4. Ensure schema declared cleanly without overwriting custom schema.
if [[ "$(trimmed_len "$(read_val TITANSIGN_SCHEMA || true)")" -eq 0 ]]; then
  set_env_key TITANSIGN_SCHEMA "titansign"
fi

# 5. Optionally set approved progressive flags; ALWAYS enforce Remote Signing and PAdES OFF.
if [[ "$ENABLE_FLAGS" == "1" ]]; then
  set_env_key INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED "true"
  set_env_key PRECONFIRMATION_REVISION_ENABLED "true"
  set_env_key TITANSIGN_ENABLED "true"
  set_env_key TITANSIGN_EMPLOYEE_CAPTURE_ENABLED "true"
  set_env_key TITANSIGN_PAPER_SCAN_ENABLED "true"
  set_env_key TITANSIGN_OPERATIONAL_FREEZE_ENABLED "true"
fi
set_env_key TITANSIGN_REMOTE_SIGNING_ENABLED "false"
set_env_key TITANSIGN_PADES_SEAL_ENABLED "false"
set_env_key TITANSIGN_PADES_SEAL_REQUIRED "false"
chmod 600 "$ENV_FILE"
echo "OK : configuration vérifiée (permissions 0600, Remote Signing=false, PAdES=false)."
