#!/usr/bin/env bash
# Non-destructive isolated restore verification (ephemeral PostgreSQL DB + temp media dir + secret/TitanSign key check).
# Never modifies live client database, media volume, or .env.client.
set -Eeuo pipefail

[[ "$#" -eq 1 ]] || { echo "Usage: $0 <backup_dir>" >&2; exit 2; }
bdir="$1"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
APP_ROOT="${CLIENT_APP_ROOT:-$ROOT_DIR}"
ENV_FILE="${CLIENT_ENV_FILE:-$APP_ROOT/deploy/client/.env.client}"
COMPOSE_FILE="${CLIENT_COMPOSE_FILE:-$APP_ROOT/deploy/client/compose.yaml}"
BACKUP_KEY_FILE="${CLIENT_BACKUP_KEY_FILE:-$HOME/.config/hahitantsoa-titan-erp/backup.key}"

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$@"
  else
    shasum -a 256 "$@"
  fi
}

sha256_check() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum -c "$@"
  else
    shasum -a 256 -c "$@"
  fi
}

read_kv() {
  local file="$1" key="$2"
  awk -F= -v k="$key" '$1 == k { print substr($0, length(k) + 2); exit }' "$file"
}

count_kv() {
  local file="$1" key="$2"
  awk -F= -v k="$key" '$1 == k { c++ } END { print c + 0 }' "$file"
}

trimmed_len() {
  local val="$1"
  printf '%s' "$val" | awk '{ gsub(/^[ \t\r\n]+|[ \t\r\n]+$/, ""); printf "%d", length($0) }'
}

[[ -d "$bdir" && ! -L "$bdir" ]] || { echo "Dossier de sauvegarde invalide : $bdir" >&2; exit 1; }
[[ -f "$BACKUP_KEY_FILE" && ! -L "$BACKUP_KEY_FILE" ]] || { echo "Clé de sauvegarde absente : $BACKUP_KEY_FILE" >&2; exit 1; }
[[ -f "$ENV_FILE" && ! -L "$ENV_FILE" ]] || { echo "Configuration absente : $ENV_FILE" >&2; exit 1; }

for req in database.dump media.tar.gz media.sha256 secrets.tar.enc MANIFEST.env SHA256SUMS; do
  [[ -f "$bdir/$req" && ! -L "$bdir/$req" ]] || { echo "Fichier requis manquant : $bdir/$req" >&2; exit 1; }
done

echo "[1/5] Vérification des empreintes SHA256SUMS..."
(cd "$bdir" && sha256_check SHA256SUMS)

work_dir="$(mktemp -d)"
chmod 700 "$work_dir"
verify_db="erp_restore_verify_$(openssl rand -hex 4)"
dc() {
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}
pg_user="$(read_kv "$ENV_FILE" POSTGRES_USER)"

cleanup() {
  local rc=$?
  dc exec -T db psql -U "$pg_user" -d postgres -v ON_ERROR_STOP=0 \
    -c "DROP DATABASE IF EXISTS \"$verify_db\" WITH (FORCE);" >/dev/null 2>&1 || true
  rm -rf -- "$work_dir"
  exit "$rc"
}
trap cleanup EXIT

echo "[2/5] Déchiffrement isolé et vérification des secrets / clés TitanSign..."
mkdir -p -m 700 "$work_dir/secrets"
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$BACKUP_KEY_FILE" \
  -in "$bdir/secrets.tar.enc" | tar -C "$work_dir/secrets" -xf -
sec_env="$work_dir/secrets/client.env"
[[ -f "$sec_env" ]] || { echo "client.env absent de l'archive chiffrée." >&2; exit 1; }
chmod 600 "$sec_env"
exp_sec_sha="$(read_kv "$bdir/MANIFEST.env" SECRETS_SHA256)"
act_sec_sha="$(sha256_file "$sec_env" | awk '{print $1}')"
[[ "$exp_sec_sha" == "$act_sec_sha" ]] || { echo "Empreinte secrets divergente." >&2; exit 1; }

# Validate TitanSign key invariants inside decrypted backup env (never print values).
for k in TITANSIGN_EVIDENCE_WRAPPING_KEY TITANSIGN_EVIDENCE_KEYRING_JSON TITANSIGN_EVIDENCE_ACTIVE_KEY_REF; do
  if [[ "$(count_kv "$sec_env" "$k")" -gt 1 ]]; then
    echo "ERREUR : clé dupliquée dans client.env sauvegardé : $k" >&2
    exit 1
  fi
done
bak_ts_enabled="$(read_kv "$sec_env" TITANSIGN_ENABLED | awk '{print tolower($0)}')"
bak_single="$(read_kv "$sec_env" TITANSIGN_EVIDENCE_WRAPPING_KEY || true)"
bak_keyring="$(read_kv "$sec_env" TITANSIGN_EVIDENCE_KEYRING_JSON || true)"
has_single="false"
has_keyring="false"
[[ "$(trimmed_len "$bak_single")" -gt 0 ]] && has_single="true"
[[ "$(trimmed_len "$bak_keyring")" -gt 0 ]] && has_keyring="true"
if [[ "$has_single" == "true" && "$has_keyring" == "true" ]]; then
  echo "ERREUR : configuration TitanSign ambiguë (WRAPPING_KEY et KEYRING_JSON simultanément renseignés)." >&2
  exit 1
fi
if [[ "$bak_ts_enabled" == "true" || "$bak_ts_enabled" == "1" ]]; then
  if [[ "$has_single" == "false" && "$has_keyring" == "false" ]]; then
    echo "ERREUR : TITANSIGN_ENABLED=true dans la sauvegarde mais aucune clé TitanSign présente." >&2
    exit 1
  fi
  if [[ "$has_single" == "true" && "$(trimmed_len "$bak_single")" -lt 32 ]]; then
    echo "ERREUR : TITANSIGN_EVIDENCE_WRAPPING_KEY trop courte (< 32 caractères)." >&2
    exit 1
  fi
fi

echo "[3/5] Extraction isolée et vérification individuelle des médias (PDF/scans)..."
mkdir -p -m 700 "$work_dir/media"
tar -C "$work_dir/media" -xzf "$bdir/media.tar.gz"
if [[ -s "$bdir/media.sha256" ]]; then
  (cd "$work_dir/media" && sha256_check "$bdir/media.sha256" >/dev/null)
fi
exp_media="$(read_kv "$bdir/MANIFEST.env" COUNT_MEDIA_FILES)"
act_media="$(find "$work_dir/media" -type f | wc -l | tr -d ' ')"
[[ "$exp_media" == "$act_media" ]] || { echo "Nombre de médias divergent ($act_media != $exp_media)." >&2; exit 1; }

echo "[4/5] Restauration PostgreSQL dans la base éphémère isolée ($verify_db)..."
dc exec -T db psql -U "$pg_user" -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$verify_db\";"
dc exec -T db pg_restore -U "$pg_user" -d "$verify_db" \
  --no-owner --no-privileges --single-transaction --exit-on-error < "$bdir/database.dump"

echo "[5/5] Comparaison des compteurs métier et schémas TitanSign..."
ts_schema="$(read_kv "$bdir/MANIFEST.env" TITANSIGN_SCHEMA)"
ts_schema="${ts_schema:-titansign}"
restored_counts="$(dc exec -T db psql -U "$pg_user" -d "$verify_db" -At -F '=' -v ON_ERROR_STOP=1 -v ts_schema="$ts_schema" -c "
WITH counts AS (
  SELECT 'COUNT_USERS' AS k, COALESCE((SELECT count(*) FROM auth_user), 0)::bigint AS v
  UNION ALL SELECT 'COUNT_RESERVATIONS', COALESCE((SELECT count(*) FROM reservations_reservationdraft), 0)::bigint
  UNION ALL SELECT 'COUNT_EVENTS', COALESCE((SELECT count(*) FROM hahitantsoa_hahitantsoaeventdraft), 0)::bigint
  UNION ALL SELECT 'COUNT_DOCUMENTS', COALESCE((SELECT count(*) FROM documents_documentinstance), 0)::bigint
  UNION ALL SELECT 'COUNT_PAYMENTS', COALESCE((SELECT count(*) FROM payments_payment), 0)::bigint
  UNION ALL SELECT 'COUNT_TITANSIGN_ROWS', COALESCE((
    SELECT sum((xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text::bigint)
    FROM information_schema.tables
    WHERE table_schema = :'ts_schema' AND table_type = 'BASE TABLE'
  ), 0)::bigint
)
SELECT k, v FROM counts ORDER BY k;
")"
for key in COUNT_USERS COUNT_RESERVATIONS COUNT_EVENTS COUNT_DOCUMENTS COUNT_PAYMENTS COUNT_TITANSIGN_ROWS; do
  exp_val="$(read_kv "$bdir/MANIFEST.env" "$key")"
  act_val="$(printf '%s\n' "$restored_counts" | awk -F= -v k="$key" '$1 == k { print $2; exit }')"
  if [[ "$exp_val" != "$act_val" ]]; then
    echo "ERREUR: compteur $key divergent ($act_val != $exp_val)." >&2
    exit 1
  fi
done

echo "OK: restauration isolée vérifiée (SHA=$(read_kv "$bdir/MANIFEST.env" GIT_SHA), migration=$(read_kv "$bdir/MANIFEST.env" LAST_MIGRATION), médias=$act_media, secrets/TitanSign valides, compteurs concordants)."
