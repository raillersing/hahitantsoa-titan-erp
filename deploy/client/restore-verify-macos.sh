#!/usr/bin/env bash
# Non-destructive isolated restore verification (ephemeral PostgreSQL DB + temp media dir + secret decryption check).
# Never modifies live client database, media volume, or .env.client.
set -Eeuo pipefail

[[ "$#" -eq 1 ]] || { echo "Usage: $0 <backup_dir>" >&2; exit 2; }
bdir="$1"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${CLIENT_ENV_FILE:-$SCRIPT_DIR/.env.client}"
COMPOSE_FILE="${CLIENT_COMPOSE_FILE:-$SCRIPT_DIR/compose.yaml}"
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
[[ -f "$work_dir/secrets/client.env" ]] || { echo "client.env absent de l'archive chiffrée." >&2; exit 1; }
exp_sec_sha="$(read_kv "$bdir/MANIFEST.env" SECRETS_SHA256)"
act_sec_sha="$(sha256_file "$work_dir/secrets/client.env" | awk '{print $1}')"
[[ "$exp_sec_sha" == "$act_sec_sha" ]] || { echo "Empreinte secrets divergente." >&2; exit 1; }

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

echo "OK: restauration isolée vérifiée (base éphémère détruite, médias=$act_media, secrets/TitanSign déchiffrés, compteurs concordants)."
