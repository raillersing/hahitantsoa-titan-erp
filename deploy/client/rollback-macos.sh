#!/usr/bin/env bash
# Safe migration-aware, key-verified, staged rollback / restore for the client local installation.
# Guarantees:
#  - Never modifies DB/media/config before verifying backup integrity AND TitanSign key compatibility.
#  - Preserves all post-backup writes in a verified safety backup (--keep-stopped, zero write window).
#  - Restores media via staging + SHA-256 verification before atomic swap (never wipes live media unverified).
#  - Restores .env.client atomically from backup when --restore-env is passed (required if keys/flags diverged).
#  - Never starts a newer application image against an older restored database.
set -Eeuo pipefail

bdir=""
CONFIRM="0"
RESTORE_ENV="0"
LEAVE_STOPPED="0"

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --confirm-rollback) CONFIRM="1"; shift ;;
    --restore-env) RESTORE_ENV="1"; shift ;;
    --leave-stopped) LEAVE_STOPPED="1"; shift ;;
    -*)
      echo "Option inconnue : $1" >&2
      exit 2
      ;;
    *)
      if [[ -z "$bdir" ]]; then bdir="$1"; else echo "Argument inattendu : $1" >&2; exit 2; fi
      shift
      ;;
  esac
done

if [[ -z "$bdir" || "$CONFIRM" != "1" ]]; then
  echo "Usage: $0 <backup_dir> --confirm-rollback [--restore-env] [--leave-stopped]" >&2
  exit 2
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
APP_ROOT="${CLIENT_APP_ROOT:-$ROOT_DIR}"
ENV_FILE="${CLIENT_ENV_FILE:-$APP_ROOT/deploy/client/.env.client}"
COMPOSE_FILE="${CLIENT_COMPOSE_FILE:-$APP_ROOT/deploy/client/compose.yaml}"
BACKUP_KEY_FILE="${CLIENT_BACKUP_KEY_FILE:-$HOME/.config/hahitantsoa-titan-erp/backup.key}"

read_kv() {
  local file="$1" key="$2"
  awk -F= -v k="$key" '$1 == k { print substr($0, length(k) + 2); exit }' "$file"
}

dc() {
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

[[ -d "$bdir" && ! -L "$bdir" ]] || { echo "Dossier de sauvegarde invalide : $bdir" >&2; exit 1; }
[[ -f "$BACKUP_KEY_FILE" && ! -L "$BACKUP_KEY_FILE" ]] || { echo "Clé de sauvegarde absente : $BACKUP_KEY_FILE" >&2; exit 1; }
[[ -f "$ENV_FILE" && ! -L "$ENV_FILE" ]] || { echo "Configuration absente : $ENV_FILE" >&2; exit 1; }
[[ -f "$COMPOSE_FILE" && ! -L "$COMPOSE_FILE" ]] || { echo "Compose absent : $COMPOSE_FILE" >&2; exit 1; }

work_dir="$(mktemp -d)"
chmod 700 "$work_dir"
cleanup() { rm -rf -- "$work_dir"; }
trap cleanup EXIT

echo "[1/7] Vérification non destructive préalable de la sauvegarde cible..."
"$SCRIPT_DIR/restore-verify-macos.sh" "$bdir"

echo "[2/7] Contrôle préalable de compatibilité des clés TitanSign et des identifiants DB..."
mkdir -p -m 700 "$work_dir/secrets"
openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$BACKUP_KEY_FILE" \
  -in "$bdir/secrets.tar.enc" | tar -C "$work_dir/secrets" -xf -
bak_env="$work_dir/secrets/client.env"
[[ -f "$bak_env" ]] || { echo "client.env absent de l'archive chiffrée." >&2; exit 1; }
chmod 600 "$bak_env"

key_mismatch="0"
for k in TITANSIGN_EVIDENCE_WRAPPING_KEY TITANSIGN_EVIDENCE_KEYRING_JSON TITANSIGN_EVIDENCE_ACTIVE_KEY_REF TITANSIGN_SCHEMA; do
  cur_v="$(read_kv "$ENV_FILE" "$k" || true)"
  bak_v="$(read_kv "$bak_env" "$k" || true)"
  if [[ "$cur_v" != "$bak_v" ]]; then
    echo "DIVERGENCE détectée sur $k (valeurs masquées)." >&2
    key_mismatch="1"
  fi
done
if [[ "$key_mismatch" == "1" && "$RESTORE_ENV" != "1" ]]; then
  echo "BLOQUÉ : incompatibilité des clés/schéma TitanSign entre .env.client actuel et la sauvegarde." >&2
  echo "Relancer avec --restore-env pour restaurer aussi la configuration exacte de la sauvegarde (l'actuelle sera conservée dans la sauvegarde de sécurité)." >&2
  exit 4
fi

# Verify DB connection identity matches before restoring .env.client automatically.
for k in POSTGRES_DB POSTGRES_USER POSTGRES_PASSWORD; do
  cur_v="$(read_kv "$ENV_FILE" "$k" || true)"
  bak_v="$(read_kv "$bak_env" "$k" || true)"
  if [[ "$RESTORE_ENV" == "1" && "$cur_v" != "$bak_v" ]]; then
    echo "BLOQUÉ : $k diffère entre .env.client actuel et la sauvegarde. Aligner les identifiants PostgreSQL avant --restore-env." >&2
    exit 4
  fi
done

target_sha="$(read_kv "$bdir/MANIFEST.env" GIT_SHA)"
target_migration="$(read_kv "$bdir/MANIFEST.env" LAST_MIGRATION)"
exp_be_img="$(read_kv "$bdir/MANIFEST.env" BACKEND_IMAGE_ID || true)"
exp_fe_img="$(read_kv "$bdir/MANIFEST.env" FRONTEND_IMAGE_ID || true)"

project_name="${COMPOSE_PROJECT_NAME:-$(awk '/^name:/ { print $2; exit }' "$COMPOSE_FILE")}"
media_vol="${CLIENT_MEDIA_VOLUME:-${project_name}_client_media_data}"
pg_user="$(read_kv "$ENV_FILE" POSTGRES_USER)"
pg_db="$(read_kv "$ENV_FILE" POSTGRES_DB)"
app_port="$(read_kv "$ENV_FILE" CLIENT_APP_PORT)"
app_port="${app_port:-5173}"

# Determine whether current compose images match the backup's recorded image IDs.
images_match="0"
cur_be_cid="$(dc ps -a -q backend 2>/dev/null | head -n 1 || true)"
cur_fe_cid="$(dc ps -a -q frontend 2>/dev/null | head -n 1 || true)"
cur_be_img="${CLIENT_ROLLBACK_BACKEND_IMAGE_ID:-}"
cur_fe_img="${CLIENT_ROLLBACK_FRONTEND_IMAGE_ID:-}"
if [[ -z "$cur_be_img" && -n "$cur_be_cid" ]]; then
  cur_be_img="$(docker inspect --format '{{.Image}}' "$cur_be_cid" 2>/dev/null || true)"
fi
if [[ -z "$cur_fe_img" && -n "$cur_fe_cid" ]]; then
  cur_fe_img="$(docker inspect --format '{{.Image}}' "$cur_fe_cid" 2>/dev/null || true)"
fi
if [[ -n "$exp_be_img" && "$exp_be_img" != "unknown" && -n "$exp_fe_img" && "$exp_fe_img" != "unknown" \
   && "$cur_be_img" == "$exp_be_img" && "$cur_fe_img" == "$exp_fe_img" ]]; then
  images_match="1"
fi

if [[ "$images_match" != "1" && "$LEAVE_STOPPED" != "1" ]]; then
  echo "BLOQUÉ : les images backend/frontend actuelles ne correspondent pas au SHA/images de la sauvegarde ($target_sha)." >&2
  echo "Attendu backend=$exp_be_img frontend=$exp_fe_img | Actuel backend=${cur_be_img:-none} frontend=${cur_fe_img:-none}" >&2
  echo "Préparer d'abord l'ancienne image (retag/rebuild $target_sha), ou passer --leave-stopped pour restaurer les données sans redémarrer l'application." >&2
  exit 5
fi

echo "[3/7] Sauvegarde de sécurité quiescée de l'état actuel (écritures post-sauvegarde préservées, --keep-stopped)..."
"$SCRIPT_DIR/backup-macos.sh" --keep-stopped

current_migration="$(dc exec -T db psql -U "$pg_user" -d "$pg_db" -At -v ON_ERROR_STOP=1 \
  -c "SELECT app || ':' || name FROM django_migrations ORDER BY id DESC LIMIT 1;" || echo unknown)"
echo "Migration actuelle : $current_migration -> cible sauvegarde : $target_migration"

echo "[4/7] Arrêt garanti des services applicatifs..."
dc stop frontend backend >/dev/null
if [[ -n "$(dc ps -q --status running backend frontend 2>/dev/null || true)" ]]; then
  echo "ERREUR : backend ou frontend encore actif." >&2
  exit 1
fi

echo "[5/7] Restauration transactionnelle PostgreSQL (single-transaction)..."
dc exec -T db pg_restore -U "$pg_user" -d "$pg_db" \
  --clean --if-exists --no-owner --no-privileges --single-transaction --exit-on-error < "$bdir/database.dump"

echo "[6/7] Restauration étagée et vérifiée du volume médias privés ($media_vol)..."
# Extract into a staging directory on the SAME volume, verify every SHA-256, keep old files until verified.
docker run --rm --entrypoint sh \
  -v "${media_vol}:/media" \
  -v "$bdir:/backup:ro" \
  redis:7.4.9-alpine -c '
    set -eu
    stage="/media/.staging_restore_$$"
    old="/media/.prev_restore_$$"
    promoted=0
    restore_prev() {
      if [ "$promoted" -eq 1 ] && [ -d "$old" ]; then
        for entry in "$old"/* "$old"/.[!.]* "$old"/..?*; do
          [ -e "$entry" ] || continue
          mv -- "$entry" /media/ || true
        done
      fi
      rm -rf -- "$stage" "$old"
    }
    trap restore_prev EXIT
    rm -rf -- "$stage" "$old"
    mkdir -p "$stage" "$old"
    tar -C "$stage" -xzf /backup/media.tar.gz
    if [ -s /backup/media.sha256 ]; then
      (cd "$stage" && sha256sum -c /backup/media.sha256 >/dev/null)
    fi
    # Move current entries (excluding staging/prev) into $old before promoting staged entries.
    for entry in /media/* /media/.[!.]* /media/..?*; do
      [ -e "$entry" ] || continue
      base="$(basename "$entry")"
      case "$base" in
        .staging_restore_*|.prev_restore_*) continue ;;
      esac
      mv -- "$entry" "$old/"
    done
    promoted=1
    for entry in "$stage"/* "$stage"/.[!.]* "$stage"/..?*; do
      [ -e "$entry" ] || continue
      mv -- "$entry" /media/
    done
    if [ -s /backup/media.sha256 ]; then
      (cd /media && sha256sum -c /backup/media.sha256 >/dev/null)
    fi
    promoted=0
    trap - EXIT
    rm -rf -- "$stage" "$old"
  '

if [[ "$RESTORE_ENV" == "1" ]]; then
  env_dir="$(dirname "$ENV_FILE")"
  tmp_env="$(mktemp "$env_dir/.env.restore.XXXXXX")"
  chmod 600 "$tmp_env"
  cp -p "$bak_env" "$tmp_env"
  mv -f "$tmp_env" "$ENV_FILE"
  echo "Configuration .env.client restaurée atomiquement depuis la sauvegarde (mode 0600)."
fi

# Verify restored DB counters match MANIFEST.env before any restart.
ts_schema="$(read_kv "$bdir/MANIFEST.env" TITANSIGN_SCHEMA)"
ts_schema="${ts_schema:-titansign}"
restored_counts="$(dc exec -T db psql -U "$pg_user" -d "$pg_db" -At -F '=' -v ON_ERROR_STOP=1 -v ts_schema="$ts_schema" -c "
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
    echo "ERREUR CRITIQUE : compteur restauré $key divergent ($act_val != $exp_val). Services maintenus arrêtés !" >&2
    exit 6
  fi
done

if [[ "$LEAVE_STOPPED" == "1" || "$images_match" != "1" ]]; then
  echo "[7/7] Données + médias + vérifications terminés. backend et frontend sont MAINTENUS ARRÊTÉS (--leave-stopped)."
  echo "Reconstruire/activer l'image correspondant au SHA $target_sha (migration $target_migration) avant de relancer backend/frontend."
  exit 0
fi

echo "[7/7] Redémarrage forcé des conteneurs (images vérifiées == $target_sha) et contrôle santé..."
dc up -d --no-build --force-recreate --wait backend frontend
curl -fsS --max-time 10 "http://127.0.0.1:${app_port}/healthz/" >/dev/null
curl -fsS --max-time 10 "http://127.0.0.1:${app_port}/readyz/" >/dev/null
echo "OK: retour arrière vérifié et /healthz/ + /readyz/ verts sur le port $app_port."
