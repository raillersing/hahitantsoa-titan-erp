#!/usr/bin/env bash
# Safe migration-aware rollback / restore for the client local installation.
# Protects existing data: verifies backup first, takes a safety backup, stages DB restore before cutover.
set -Eeuo pipefail

if [[ "$#" -ne 2 || "$2" != "--confirm-rollback" ]]; then
  echo "Usage: $0 <backup_dir> --confirm-rollback" >&2
  echo "Ce script crée d'abord une sauvegarde de sécurité puis restaure base + médias + configuration." >&2
  exit 2
fi

bdir="$1"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${CLIENT_ENV_FILE:-$SCRIPT_DIR/.env.client}"
COMPOSE_FILE="${CLIENT_COMPOSE_FILE:-$SCRIPT_DIR/compose.yaml}"
BACKUP_KEY_FILE="${CLIENT_BACKUP_KEY_FILE:-$HOME/.config/hahitantsoa-titan-erp/backup.key}"

read_kv() {
  local file="$1" key="$2"
  awk -F= -v k="$key" '$1 == k { print substr($0, length(k) + 2); exit }' "$file"
}

dc() {
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

[[ -d "$bdir" && ! -L "$bdir" ]] || { echo "Dossier de sauvegarde invalide : $bdir" >&2; exit 1; }
[[ -f "$BACKUP_KEY_FILE" ]] || { echo "Clé de sauvegarde absente : $BACKUP_KEY_FILE" >&2; exit 1; }
[[ -f "$ENV_FILE" ]] || { echo "Configuration absente : $ENV_FILE" >&2; exit 1; }

echo "[1/6] Vérification non destructive préalable de la sauvegarde cible..."
"$SCRIPT_DIR/restore-verify-macos.sh" "$bdir"

echo "[2/6] Sauvegarde de sécurité de l'état actuel avant retour arrière..."
"$SCRIPT_DIR/backup-macos.sh"

pg_user="$(read_kv "$ENV_FILE" POSTGRES_USER)"
pg_db="$(read_kv "$ENV_FILE" POSTGRES_DB)"
project_name="${COMPOSE_PROJECT_NAME:-$(awk '/^name:/ { print $2; exit }' "$COMPOSE_FILE")}"
media_vol="${CLIENT_MEDIA_VOLUME:-${project_name}_client_media_data}"
target_migration="$(read_kv "$bdir/MANIFEST.env" LAST_MIGRATION)"
current_migration="$(dc exec -T db psql -U "$pg_user" -d "$pg_db" -At -v ON_ERROR_STOP=1 \
  -c "SELECT app || ':' || name FROM django_migrations ORDER BY id DESC LIMIT 1;" || echo unknown)"
echo "Migration actuelle : $current_migration -> cible sauvegarde : $target_migration"

work_dir="$(mktemp -d)"
chmod 700 "$work_dir"
cleanup() { rm -rf -- "$work_dir"; }
trap cleanup EXIT

echo "[3/6] Arrêt des services applicatifs..."
dc stop frontend backend >/dev/null

echo "[4/6] Restauration transactionnelle PostgreSQL (clean + single-transaction)..."
dc exec -T db pg_restore -U "$pg_user" -d "$pg_db" \
  --clean --if-exists --no-owner --no-privileges --single-transaction --exit-on-error < "$bdir/database.dump"

echo "[5/6] Restauration contrôlée du volume médias privés ($media_vol) et contrôle clé TitanSign..."
docker run --rm --entrypoint sh -v "${media_vol}:/media" -v "$bdir:/backup:ro" redis:7.4.9-alpine \
  -c 'set -e; find /media -mindepth 1 -delete; tar -C /media -xzf /backup/media.tar.gz'
cur_ts_key="$(awk -F= '$1 == "TITANSIGN_EVIDENCE_WRAPPING_KEY" { print substr($0, length($1)+2); exit }' "$ENV_FILE")"
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$BACKUP_KEY_FILE" \
  -in "$bdir/secrets.tar.enc" | tar -C "$work_dir" -xf -
bak_ts_key="$(awk -F= '$1 == "TITANSIGN_EVIDENCE_WRAPPING_KEY" { print substr($0, length($1)+2); exit }' "$work_dir/client.env")"
if [[ -n "$bak_ts_key" && "$cur_ts_key" != "$bak_ts_key" ]]; then
  echo "ATTENTION : TITANSIGN_EVIDENCE_WRAPPING_KEY diffère entre .env.client et la sauvegarde (conserver les clés dans le trousseau versionné)." >&2
fi

echo "[6/6] Redémarrage (conserver la version d'image correspondant à $target_migration) et contrôle santé..."
dc up -d --no-build --wait backend frontend
curl -fsS --max-time 10 http://127.0.0.1:5173/healthz/ >/dev/null
curl -fsS --max-time 10 http://127.0.0.1:5173/readyz/ >/dev/null
echo "OK: retour arrière terminé et contrôles /healthz/ + /readyz/ verts."
echo "IMPORTANT : assurez-vous d'exécuter l'image correspondant au SHA $(read_kv "$bdir/MANIFEST.env" GIT_SHA) pour rester compatible avec la migration $target_migration."
