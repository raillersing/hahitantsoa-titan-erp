#!/usr/bin/env bash
# Quiesced, integrity-checked client backup (PostgreSQL + private media PDFs/scans + encrypted secrets/TitanSign keys).
# Reuses the same manifest and encryption format principles as deploy/collective-uat/ergon-collective.sh.
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
ENV_FILE="${CLIENT_ENV_FILE:-$SCRIPT_DIR/.env.client}"
COMPOSE_FILE="${CLIENT_COMPOSE_FILE:-$SCRIPT_DIR/compose.yaml}"
BACKUP_ROOT="${CLIENT_BACKUP_ROOT:-$ROOT_DIR/backups/client}"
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

read_env_value() {
  local key="$1"
  awk -F= -v k="$key" '$1 == k { print substr($0, length(k) + 2); exit }' "$ENV_FILE"
}

for bin in docker openssl tar awk wc; do
  command -v "$bin" >/dev/null 2>&1 || { echo "Outil requis absent : $bin" >&2; exit 1; }
done
[[ -f "$ENV_FILE" && ! -L "$ENV_FILE" ]] || { echo "Configuration absente ou invalide : $ENV_FILE" >&2; exit 1; }

# Ensure dedicated encryption key stored OUTSIDE the backup archive and repo (chmod 0600).
key_dir="$(dirname "$BACKUP_KEY_FILE")"
mkdir -p -m 700 "$key_dir"
if [[ ! -f "$BACKUP_KEY_FILE" ]]; then
  (umask 077 && openssl rand -hex 32 > "$BACKUP_KEY_FILE")
  echo "Clé de sauvegarde créée hors dépôt : $BACKUP_KEY_FILE (conserver séparément !)"
fi
chmod 600 "$BACKUP_KEY_FILE"

mkdir -p -m 700 "$BACKUP_ROOT"
stamp="$(date -u +%Y%m%dT%H%M%SZ)-$(openssl rand -hex 3)"
bdir="$BACKUP_ROOT/client-backup-$stamp"
[[ ! -e "$bdir" && ! -L "$bdir" ]] || { echo "Dossier de sauvegarde existant : $bdir" >&2; exit 2; }
mkdir -p -m 700 "$bdir"

dc() {
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

project_name="${COMPOSE_PROJECT_NAME:-$(awk '/^name:/ { print $2; exit }' "$COMPOSE_FILE")}"
media_vol="${CLIENT_MEDIA_VOLUME:-${project_name}_client_media_data}"
pg_user="$(read_env_value POSTGRES_USER)"
pg_db="$(read_env_value POSTGRES_DB)"
titansign_schema="$(read_env_value TITANSIGN_SCHEMA)"
titansign_schema="${titansign_schema:-titansign}"
git_sha="$(git -C "$ROOT_DIR" rev-parse HEAD 2>/dev/null || echo unknown)"

was_running="0"
if [[ -n "$(dc ps -q --status running backend 2>/dev/null || true)" ]]; then
  was_running="1"
fi

stage_sec=""
resume_writers() {
  if [[ "$was_running" == "1" ]]; then
    echo "[quiesce] Redémarrage garanti des services applicatifs (backend, frontend)..."
    dc up -d --no-build --no-recreate --wait backend frontend
  fi
}
cleanup() {
  local rc=$?
  if [[ -n "$stage_sec" && -d "$stage_sec" ]]; then rm -rf -- "$stage_sec"; fi
  resume_writers || rc=1
  exit "$rc"
}
trap cleanup EXIT

quiesced_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
if [[ "$was_running" == "1" ]]; then
  echo "[1/5] Arrêt temporaire des écrivains applicatifs (frontend, backend — db/redis actifs)..."
  dc stop frontend backend >/dev/null
else
  echo "[1/5] Écrivains applicatifs déjà arrêtés."
fi

echo "[2/5] Sauvegarde PostgreSQL ($pg_db) + LSN & compteurs cohérents..."
pg_lsn="$(dc exec -T db psql -U "$pg_user" -d "$pg_db" -At -v ON_ERROR_STOP=1 \
  -c "SELECT pg_current_wal_lsn()::text;")"
db_counts="$(dc exec -T db psql -U "$pg_user" -d "$pg_db" -At -F '=' -v ON_ERROR_STOP=1 -v ts_schema="$titansign_schema" -c "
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
migration_head="$(dc exec -T db psql -U "$pg_user" -d "$pg_db" -At -v ON_ERROR_STOP=1 \
  -c "SELECT app || ':' || name FROM django_migrations ORDER BY id DESC LIMIT 1;" || echo unknown)"
dc exec -T db pg_dump -U "$pg_user" -d "$pg_db" -Fc -Z6 --no-owner --no-acl > "$bdir/database.dump"
chmod 600 "$bdir/database.dump"
[[ -s "$bdir/database.dump" ]] || { echo "database.dump vide." >&2; exit 1; }

echo "[3/5] Sauvegarde des PDF, scans et médias privés ($media_vol)..."
docker run --rm --entrypoint sh -v "${media_vol}:/media:ro" redis:7.4.9-alpine \
  -c 'cd /media && find . -type f | LC_ALL=C sort | while IFS= read -r rel; do sha256sum -- "$rel"; done' \
  > "$bdir/media.sha256"
chmod 600 "$bdir/media.sha256"
docker run --rm --entrypoint sh -v "${media_vol}:/media:ro" redis:7.4.9-alpine \
  -c 'tar -C /media -czf - .' > "$bdir/media.tar.gz"
chmod 600 "$bdir/media.tar.gz"
[[ -s "$bdir/media.tar.gz" ]] || { echo "media.tar.gz vide." >&2; exit 1; }

echo "[4/5] Chiffrement AES-256-CBC PBKDF2 des secrets et clés TitanSign..."
stage_sec="$(mktemp -d "$key_dir/.backup-sec-XXXXXX")"
chmod 700 "$stage_sec"
cp -p "$ENV_FILE" "$stage_sec/client.env"
chmod 600 "$stage_sec/client.env"
secrets_sha="$(sha256_file "$stage_sec/client.env" | awk '{print $1}')"
tar -C "$stage_sec" -cf - . | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt \
  -pass "file:$BACKUP_KEY_FILE" -out "$bdir/secrets.tar.enc"
chmod 600 "$bdir/secrets.tar.enc"
rm -rf -- "$stage_sec"
stage_sec=""

# Check whether TitanSign wrapping key is recorded (presence boolean only; never print value).
ts_key_present="false"
if [[ -n "$(read_env_value TITANSIGN_EVIDENCE_WRAPPING_KEY || true)" ]]; then
  ts_key_present="true"
fi
media_count="$(wc -l < "$bdir/media.sha256" | tr -d ' ')"

resume_writers
trap - EXIT
resumed_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

cat > "$bdir/MANIFEST.env" <<EOF
BACKUP_FORMAT=ergon-client-quiesced-v1
CONSISTENCY_MODE=quiesced_app_writers_stopped
QUIESCED_AT=$quiesced_at
RESUMED_AT=$resumed_at
GIT_SHA=$git_sha
PG_WAL_LSN=$pg_lsn
LAST_MIGRATION=$migration_head
TITANSIGN_SCHEMA=$titansign_schema
TITANSIGN_WRAPPING_KEY_PRESENT=$ts_key_present
SECRETS_SHA256=$secrets_sha
SECRETS_ENCRYPTION=openssl-aes-256-cbc-pbkdf2-200000
COUNT_MEDIA_FILES=$media_count
$db_counts
EOF
chmod 600 "$bdir/MANIFEST.env"

echo "[5/5] Génération et vérification SHA256SUMS..."
(
  cd "$bdir"
  sha256_file database.dump media.tar.gz media.sha256 secrets.tar.enc MANIFEST.env > SHA256SUMS
  chmod 600 SHA256SUMS
  sha256_check SHA256SUMS
)
echo "OK: sauvegarde client cohérente vérifiée : $bdir (LSN=${pg_lsn}, media=${media_count}, secrets chiffrés)."
