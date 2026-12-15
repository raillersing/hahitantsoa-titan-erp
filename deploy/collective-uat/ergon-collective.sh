#!/usr/bin/env bash
set -Eeuo pipefail

# Ergon ERP — Private Collective Reception Orchestrator (Non-Production).
#
# Operates strictly on the dedicated `ergon_collective_uat` Compose stack,
# storing all secrets, credentials, and backups OUTSIDE the Git repository
# under ERGON_COLLECTIVE_CONFIG_DIR (chmod 0700).
#
# Security & integrity invariants:
# - Refuses remote Docker daemons (DOCKER_HOST / DOCKER_TLS_VERIFY / non-local context).
# - NEVER touches production containers, volumes, networks, or ports 80/443.
# - Refuses wildcard WAN binds (0.0.0.0 / ::) and privileged ports (<1024).
# - NEVER exposes Vite dev server or Django runserver.
# - NEVER bind-mounts host secret directories into non-root containers:
#   host generates synthetic passwords under umask 077, writes credentials.txt
#   directly on the host (chmod 0600), and passes passwords only via stdin JSON.
# - Keeps TITANSIGN_ENABLED=false in delivery code & initial deployment;
#   enables internal-only TitanSign ONLY via `enable-titansign-internal`
#   while locking physical Wacom, external providers, biometrics & SaaS OFF.
# - NEVER wipes tester data on `update-from-main` (takes mandatory verified
#   backup before upgrading and runs idempotent forward migrations only).

umask 077

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)"
REPO_ROOT_REAL="$(realpath -e "$REPO_ROOT")"
COMMON_REPO_ROOT="$REPO_ROOT_REAL"
if git -C "$REPO_ROOT_REAL" rev-parse --git-common-dir >/dev/null 2>&1; then
  COMMON_GIT_DIR="$(CDPATH= cd -- "$REPO_ROOT_REAL" && realpath -e "$(git rev-parse --git-common-dir)")"
  COMMON_REPO_ROOT="$(dirname -- "$COMMON_GIT_DIR")"
fi

COMPOSE_FILE="$SCRIPT_DIR/compose.collective.yaml"
COMPOSE_PROJECT="ergon_collective_uat"

CONFIG_DIR="${ERGON_COLLECTIVE_CONFIG_DIR:-/etc/ergon-collective-uat}"
if [ ! -w "$(dirname "$CONFIG_DIR")" ] && [ ! -d "$CONFIG_DIR" ] && [ -z "${ERGON_COLLECTIVE_CONFIG_DIR:-}" ]; then
  CONFIG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/ergon-collective-uat"
fi
ENV_FILE="$CONFIG_DIR/collective.env"
CREDS_FILE="$CONFIG_DIR/credentials.txt"
SEEDED_MARKER="$CONFIG_DIR/seeded.marker"
BACKUPS_ROOT="${ERGON_COLLECTIVE_BACKUP_ROOT:-$CONFIG_DIR/backups}"

ALLOWED_ENV_KEYS="COLLECTIVE_FQDN|COLLECTIVE_BIND_IP|COLLECTIVE_HTTPS_PORT|COLLECTIVE_ALLOWED_CIDRS|ERGON_COLLECTIVE_PG_DB|ERGON_COLLECTIVE_PG_ADMIN_USER|ERGON_COLLECTIVE_PG_APP_USER|ERGON_COLLECTIVE_DJANGO_SECRET_KEY|ERGON_COLLECTIVE_PG_ADMIN_PASSWORD|ERGON_COLLECTIVE_PG_APP_PASSWORD|ERGON_COLLECTIVE_REDIS_PASSWORD|ERGON_COLLECTIVE_TITANSIGN_TENANT_ID|ERGON_COLLECTIVE_TITANSIGN_WRAPPING_KEY|TITANSIGN_ENABLED|TITANSIGN_EMPLOYEE_CAPTURE_ENABLED|TITANSIGN_PAPER_SCAN_ENABLED|TITANSIGN_OPERATIONAL_FREEZE_ENABLED"

print_usage() {
  cat <<'USAGE'
Usage:
  bash deploy/collective-uat/ergon-collective.sh <commande> [options]

Commandes :
  init-config                 Initialise la configuration et les secrets synthétiques hors dépôt (0700/0600).
  deploy-off                  Déploie la recette collective en mode TitanSign OFF (vérification initiale).
  enable-titansign-internal   Active TitanSign interne uniquement (capture + scan papier) sans perte de données.
  disable-titansign           Désactive TitanSign sans perte de données.
  update-from-main            Sauvegarde préalable + reconstruction depuis main + migrations (préserve les dossiers).
  add-tester                  Crée un compte individuel employé (--username --role --first-name --last-name [--email]).
  backup                      Sauvegarde dédiée (PG custom dump + médias privés + SHA256SUMS).
  restore-verify <backup_dir> Vérifie une sauvegarde dans une base temporaire isolée (non destructif).
  status                      Affiche l'état des conteneurs, santé, SHA et drapeaux TitanSign.
  logs [service]              Affiche les derniers journaux structurés.
  stop                        Arrêt non destructif (préserve base, médias et comptes).
USAGE
}

require_local_docker_daemon() {
  if [ -n "${DOCKER_HOST:-}" ]; then
    case "$DOCKER_HOST" in
      unix:///*|npipe:////./pipe/*) ;;
      *)
        echo "ERROR: DOCKER_HOST distant interdit pour la recette collective ($DOCKER_HOST)." >&2
        exit 2
        ;;
    esac
  fi
  if [ -n "${DOCKER_TLS_VERIFY:-}" ] && [ "$DOCKER_TLS_VERIFY" != "0" ]; then
    echo "ERROR: DOCKER_TLS_VERIFY actif détecté ; refus de cibler un daemon distant." >&2
    exit 2
  fi
  local ctx endpoint
  ctx="$(docker context show 2>/dev/null || true)"
  endpoint="$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
  case "$endpoint" in
    unix:///*|npipe:////./pipe/*) ;;
    *)
      echo "ERROR: contexte Docker non local refusé (context=${ctx:-?}, endpoint=${endpoint:-?})." >&2
      exit 2
      ;;
  esac
}

require_tools() {
  for bin in docker openssl realpath stat sha256sum python3; do
    if ! command -v "$bin" >/dev/null 2>&1; then
      echo "ERROR: outil requis introuvable : $bin" >&2
      exit 1
    fi
  done
  if ! docker compose version >/dev/null 2>&1; then
    echo "ERROR: 'docker compose' v2 est requis." >&2
    exit 1
  fi
  require_local_docker_daemon
}

check_no_symlinks_on_path() {
  local raw_path="$1"
  local cur=""
  local part
  IFS='/' read -r -a parts <<<"$raw_path"
  for part in "${parts[@]}"; do
    [ -z "$part" ] && continue
    cur="$cur/$part"
    if [ -L "$cur" ]; then
      echo "ERROR: lien symbolique interdit dans le chemin : $cur" >&2
      exit 2
    fi
  done
}

validate_external_dir() {
  local raw_path="$1"
  local label="$2"
  case "$raw_path" in
    /*) ;;
    *)
      echo "ERROR: $label doit être un chemin absolu : $raw_path" >&2
      exit 2
      ;;
  esac
  case "/$raw_path/" in
    */../*)
      echo "ERROR: composant '..' interdit dans $label : $raw_path" >&2
      exit 2
      ;;
  esac
  check_no_symlinks_on_path "$raw_path"
  local resolved home_real
  resolved="$(realpath -m "$raw_path")"
  home_real="$(realpath -m "$HOME")"
  case "$resolved" in
    "$REPO_ROOT_REAL"|"$REPO_ROOT_REAL"/*|"$COMMON_REPO_ROOT"|"$COMMON_REPO_ROOT"/*)
      echo "ERROR: $label ne doit JAMAIS résider dans le dépôt Git : $resolved" >&2
      exit 2
      ;;
    /|/tmp|/var|/var/tmp|/etc|/usr|/root|"$home_real")
      echo "ERROR: $label interdit : $resolved" >&2
      exit 2
      ;;
  esac
}

validate_network_settings() {
  local fqdn="$1"
  local bind_ip="$2"
  local https_port="$3"
  local allowed_cidrs="$4"

  if ! printf '%s\n' "$fqdn" | grep -Eq '^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$'; then
    echo "ERROR: COLLECTIVE_FQDN invalide (espaces et métacaractères interdits) : $fqdn" >&2
    exit 2
  fi
  case "$bind_ip" in
    0.0.0.0|::|::0|"")
      echo "ERROR: COLLECTIVE_BIND_IP ne doit pas écouter sur toutes les interfaces ($bind_ip). Utiliser 127.0.0.1 ou une IP LAN/VPN privée dédiée." >&2
      exit 2
      ;;
  esac
  if ! printf '%s\n' "$bind_ip" | grep -Eq '^[0-9a-fA-F.:]+$'; then
    echo "ERROR: COLLECTIVE_BIND_IP invalide : $bind_ip" >&2
    exit 2
  fi
  if ! printf '%s\n' "$https_port" | grep -Eq '^[0-9]+$' || [ "$https_port" -lt 1024 ] || [ "$https_port" -gt 65535 ]; then
    echo "ERROR: COLLECTIVE_HTTPS_PORT doit être un port non privilégié (1024..65535, jamais 80/443 de production) : $https_port" >&2
    exit 2
  fi
  if ! printf '%s\n' "$allowed_cidrs" | grep -Eq '^[0-9a-fA-F.:/ ]+$'; then
    echo "ERROR: COLLECTIVE_ALLOWED_CIDRS invalide : $allowed_cidrs" >&2
    exit 2
  fi
}

load_env_safely() {
  validate_external_dir "$CONFIG_DIR" "ERGON_COLLECTIVE_CONFIG_DIR"
  validate_external_dir "$BACKUPS_ROOT" "ERGON_COLLECTIVE_BACKUP_ROOT"
  if [ ! -f "$ENV_FILE" ] || [ -L "$ENV_FILE" ]; then
    echo "ERROR: configuration absente ou invalide ($ENV_FILE). Exécuter d'abord : init-config" >&2
    exit 2
  fi
  local mode uid my_uid
  my_uid="$(id -u)"
  uid="$(stat -c '%u' "$ENV_FILE")"
  mode="$(stat -c '%a' "$ENV_FILE")"
  if [ "$uid" != "$my_uid" ] || [ "$mode" != "600" ]; then
    echo "ERROR: $ENV_FILE doit appartenir à l'utilisateur courant en mode 600 (uid=$uid mode=$mode)." >&2
    exit 2
  fi
  while IFS= read -r line || [ -n "$line" ]; do
    [ -z "$line" ] && continue
    case "$line" in
      \#*) continue ;;
    esac
    if ! printf '%s\n' "$line" | grep -Eq '^[A-Z][A-Z0-9_]*=[A-Za-z0-9._:/,@+ -]+$'; then
      echo "ERROR: ligne suspecte ou invalide dans $ENV_FILE" >&2
      exit 2
    fi
    local key="${line%%=*}"
    local val="${line#*=}"
    if ! printf '%s\n' "$key" | grep -Eq "^(${ALLOWED_ENV_KEYS})$"; then
      echo "ERROR: clé non autorisée '$key' dans $ENV_FILE" >&2
      exit 2
    fi
    printf -v "$key" '%s' "$val"
  done <"$ENV_FILE"
  validate_network_settings "$COLLECTIVE_FQDN" "$COLLECTIVE_BIND_IP" "$COLLECTIVE_HTTPS_PORT" "$COLLECTIVE_ALLOWED_CIDRS"
}

dc() {
  docker compose -p "$COMPOSE_PROJECT" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

set_env_key() {
  local key="$1"
  local value="$2"
  local tmp_file
  tmp_file="$(mktemp "$CONFIG_DIR/.collective.env.XXXXXX")"
  chmod 600 "$tmp_file"
  awk -v k="$key" -v v="$value" '
    BEGIN { found = 0 }
    index($0, k "=") == 1 { print k "=" v; found = 1; next }
    { print }
    END { if (!found) print k "=" v }
  ' "$ENV_FILE" >"$tmp_file"
  mv -f "$tmp_file" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
}

gen_tester_password() {
  printf 'ErgonRec-%s-2026\n' "$(openssl rand -base64 15 | tr '+/' '-_' | tr -d '=')"
}

cmd_init_config() {
  require_tools
  validate_external_dir "$CONFIG_DIR" "ERGON_COLLECTIVE_CONFIG_DIR"
  validate_external_dir "$BACKUPS_ROOT" "ERGON_COLLECTIVE_BACKUP_ROOT"
  if [ -L "$ENV_FILE" ]; then
    echo "ERROR: $ENV_FILE ne doit pas être un lien symbolique." >&2
    exit 2
  fi
  if [ -f "$ENV_FILE" ]; then
    echo "INFO: configuration déjà présente ($ENV_FILE) — aucune clé régénérée."
    exit 0
  fi

  local fqdn bind_ip https_port allowed_cidrs dj_secret pg_adm_pw pg_app_pw redis_pw tenant_uuid wrap_key
  fqdn="${COLLECTIVE_FQDN:-recette.ergon.lan}"
  bind_ip="${COLLECTIVE_BIND_IP:-127.0.0.1}"
  https_port="${COLLECTIVE_HTTPS_PORT:-8443}"
  allowed_cidrs="${COLLECTIVE_ALLOWED_CIDRS:-127.0.0.1/32 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10}"
  validate_network_settings "$fqdn" "$bind_ip" "$https_port" "$allowed_cidrs"

  mkdir -m 700 -p "$CONFIG_DIR" "$BACKUPS_ROOT"
  chmod 700 "$CONFIG_DIR" "$BACKUPS_ROOT"

  dj_secret="$(openssl rand -hex 48)"
  pg_adm_pw="ColAdm$(openssl rand -hex 16)"
  pg_app_pw="ColApp$(openssl rand -hex 16)"
  redis_pw="ColRed$(openssl rand -hex 16)"
  tenant_uuid="$(cat /proc/sys/kernel/random/uuid)"
  wrap_key="collective-synth-key-$(openssl rand -hex 32)"

  cat >"$ENV_FILE" <<EOF
COLLECTIVE_FQDN=$fqdn
COLLECTIVE_BIND_IP=$bind_ip
COLLECTIVE_HTTPS_PORT=$https_port
COLLECTIVE_ALLOWED_CIDRS=$allowed_cidrs
ERGON_COLLECTIVE_PG_DB=ergon_collective_uat
ERGON_COLLECTIVE_PG_ADMIN_USER=ergon_collective_migrator
ERGON_COLLECTIVE_PG_APP_USER=ergon_collective_app
ERGON_COLLECTIVE_DJANGO_SECRET_KEY=$dj_secret
ERGON_COLLECTIVE_PG_ADMIN_PASSWORD=$pg_adm_pw
ERGON_COLLECTIVE_PG_APP_PASSWORD=$pg_app_pw
ERGON_COLLECTIVE_REDIS_PASSWORD=$redis_pw
ERGON_COLLECTIVE_TITANSIGN_TENANT_ID=$tenant_uuid
ERGON_COLLECTIVE_TITANSIGN_WRAPPING_KEY=$wrap_key
TITANSIGN_ENABLED=false
TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=false
TITANSIGN_PAPER_SCAN_ENABLED=false
TITANSIGN_OPERATIONAL_FREEZE_ENABLED=false
EOF
  chmod 600 "$ENV_FILE"
  echo "OK: configuration recette collective initialisée dans $ENV_FILE (chmod 0600, TitanSign=OFF par défaut)."
}

cmd_deploy_off() {
  require_tools
  load_env_safely
  set_env_key TITANSIGN_ENABLED false
  set_env_key TITANSIGN_EMPLOYEE_CAPTURE_ENABLED false
  set_env_key TITANSIGN_PAPER_SCAN_ENABLED false
  set_env_key TITANSIGN_OPERATIONAL_FREEZE_ENABLED false
  load_env_safely

  echo "[1/4] Construction des images Gunicorn + SPA statique Nginx (SHA=$(git -C "$REPO_ROOT_REAL" rev-parse --short HEAD))..."
  dc build

  echo "[2/4] Démarrage DB, Redis, migrations et services (TitanSign OFF)..."
  dc up -d --wait

  if [ ! -f "$SEEDED_MARKER" ]; then
    echo "[3/4] Peuplement initial unique des données synthétiques et des 5 comptes de référence..."
    if [ -L "$CREDS_FILE" ]; then
      echo "ERROR: $CREDS_FILE ne doit pas être un lien symbolique." >&2
      exit 2
    fi
    local pw_dir pw_com pw_cpt pw_log pw_sr seed_json
    pw_dir="$(gen_tester_password)"
    pw_com="$(gen_tester_password)"
    pw_cpt="$(gen_tester_password)"
    pw_log="$(gen_tester_password)"
    pw_sr="$(gen_tester_password)"

    seed_json="$(printf '{"passwords":{"recette_direction":"%s","recette_commercial":"%s","recette_comptable":"%s","recette_logistique":"%s","recette_sans_role":"%s"}}\n' \
      "$pw_dir" "$pw_com" "$pw_cpt" "$pw_log" "$pw_sr")"
    printf '%s\n' "$seed_json" | dc run -T --rm --no-deps \
      -e POSTGRES_USER="$ERGON_COLLECTIVE_PG_ADMIN_USER" \
      -e POSTGRES_PASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" \
      migrate python /app/deploy/collective-uat/seed_collective.py --mode seed-initial

    cat >"$CREDS_FILE" <<EOF
# Identifiants synthétiques privés — Recette collective ERP Ergon (HORS PRODUCTION)
# NE JAMAIS COMMITER, PARTAGER DANS UN LOG OU RÉUTILISER EN PRODUCTION.

[Direction / Gérance]
  Identifiant  : recette_direction
  Mot de passe : $pw_dir

[Commercial]
  Identifiant  : recette_commercial
  Mot de passe : $pw_com

[Comptabilité / Caisse]
  Identifiant  : recette_comptable
  Mot de passe : $pw_cpt

[Logistique / Magasinier]
  Identifiant  : recette_logistique
  Mot de passe : $pw_log

[Sans rôle (contrôle négatif)]
  Identifiant  : recette_sans_role
  Mot de passe : $pw_sr
EOF
    chmod 600 "$CREDS_FILE"
    printf 'SEEDED_AT=%s\nSEEDED_SHA=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(git -C "$REPO_ROOT_REAL" rev-parse HEAD)" >"$SEEDED_MARKER"
    chmod 600 "$SEEDED_MARKER"
  else
    echo "[3/4] Instance déjà peuplée (conservation intégrale des dossiers créés par les employés)."
  fi

  echo "[4/4] Vérification du rôle runtime PostgreSQL restreint (${ERGON_COLLECTIVE_PG_APP_USER}, NOSUPERUSER)..."
  dc exec -T backend python /app/deploy/collective-uat/seed_collective.py --mode verify-runtime

  echo ""
  echo "OK: Recette collective déployée en mode TitanSign OFF."
  echo "URL privée configurée : https://${COLLECTIVE_FQDN}:${COLLECTIVE_HTTPS_PORT}"
  echo "Identifiants initiaux : $CREDS_FILE (chmod 0600)"
}

cmd_toggle_titansign() {
  local mode="$1"
  require_tools
  load_env_safely
  if [ "$mode" = "on" ]; then
    set_env_key TITANSIGN_ENABLED true
    set_env_key TITANSIGN_EMPLOYEE_CAPTURE_ENABLED true
    set_env_key TITANSIGN_PAPER_SCAN_ENABLED true
    set_env_key TITANSIGN_OPERATIONAL_FREEZE_ENABLED true
  else
    set_env_key TITANSIGN_ENABLED false
    set_env_key TITANSIGN_EMPLOYEE_CAPTURE_ENABLED false
    set_env_key TITANSIGN_PAPER_SCAN_ENABLED false
    set_env_key TITANSIGN_OPERATIONAL_FREEZE_ENABLED false
  fi
  echo "Rechargement du service backend (mode TitanSign=${mode^^}, Wacom/externes/biométrie/SaaS verrouillés OFF)..."
  dc up -d --no-deps --wait backend
  dc exec -T backend python /app/deploy/collective-uat/seed_collective.py --mode verify-runtime
  echo "OK: TitanSign interne ${mode^^} dans la recette collective (données testeurs conservées)."
}

cmd_backup() {
  require_tools
  load_env_safely
  mkdir -m 700 -p "$BACKUPS_ROOT"
  chmod 700 "$BACKUPS_ROOT"
  local ts bdir
  ts="$(date -u +%Y%m%dT%H%M%SZ)-$(openssl rand -hex 3)"
  bdir="$BACKUPS_ROOT/collective-backup-$ts"
  if [ -e "$bdir" ] || [ -L "$bdir" ]; then
    echo "ERROR: dossier de sauvegarde déjà existant : $bdir" >&2
    exit 2
  fi
  mkdir -m 700 -p "$bdir"
  chmod 700 "$bdir"

  echo "[1/3] Sauvegarde PostgreSQL ($ERGON_COLLECTIVE_PG_DB)..."
  dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db \
    pg_dump -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d "$ERGON_COLLECTIVE_PG_DB" -Fc -Z6 --no-owner --no-acl \
    >"$bdir/database.dump"
  chmod 600 "$bdir/database.dump"
  if [ ! -s "$bdir/database.dump" ]; then
    echo "ERROR: database.dump vide après pg_dump." >&2
    exit 1
  fi

  echo "[2/3] Sauvegarde des médias privés..."
  dc exec -T backend tar -C /var/lib/ergon/media -czf - . >"$bdir/media.tar.gz"
  chmod 600 "$bdir/media.tar.gz"
  if [ ! -s "$bdir/media.tar.gz" ]; then
    echo "ERROR: media.tar.gz vide après archivage." >&2
    exit 1
  fi

  cp -p "$ENV_FILE" "$bdir/collective.env"
  chmod 600 "$bdir/collective.env"
  printf 'BACKUP_AT=%s\nGIT_SHA=%s\n' "$ts" "$(git -C "$REPO_ROOT_REAL" rev-parse HEAD 2>/dev/null || echo unknown)" >"$bdir/MANIFEST.txt"
  chmod 600 "$bdir/MANIFEST.txt"

  echo "[3/3] Empreintes SHA256SUMS..."
  (
    cd "$bdir"
    sha256sum -- database.dump media.tar.gz collective.env MANIFEST.txt >SHA256SUMS
    chmod 600 SHA256SUMS
    sha256sum -c SHA256SUMS
  )
  echo "OK: sauvegarde recette collective créée et vérifiée : $bdir"
}

cmd_restore_verify() {
  local bdir="${1:-}"
  if [ -z "$bdir" ] || [ -L "$bdir" ] || [ ! -d "$bdir" ]; then
    echo "ERROR: spécifier un dossier de sauvegarde standard valide." >&2
    exit 2
  fi
  require_tools
  load_env_safely
  validate_external_dir "$bdir" "backup_dir"
  if [ -L "$bdir/SHA256SUMS" ] || [ ! -f "$bdir/SHA256SUMS" ]; then
    echo "ERROR: SHA256SUMS absent ou lien symbolique dans $bdir." >&2
    exit 2
  fi
  for req in database.dump media.tar.gz collective.env MANIFEST.txt; do
    if ! grep -Fq "  $req" "$bdir/SHA256SUMS"; then
      echo "ERROR: artefact obligatoire non couvert par SHA256SUMS : $req" >&2
      exit 2
    fi
  done
  (cd "$bdir" && sha256sum -c SHA256SUMS)

  # Validate tar archive members (no absolute paths, '..', symlinks, hardlinks, device nodes)
  python3 - "$bdir/media.tar.gz" <<'PY'
import sys, tarfile
from pathlib import Path

with tarfile.open(sys.argv[1], "r:gz") as tf:
    for m in tf.getmembers():
        if m.name in (".", "./"):
            continue
        if m.name.startswith("/") or ".." in Path(m.name).parts:
            raise SystemExit(f"ERROR: chemin dangereux dans media.tar.gz : {m.name!r}")
        if m.issym() or m.islnk() or m.ischr() or m.isblk() or m.isfifo():
            raise SystemExit(f"ERROR: entrée spéciale/lien interdite dans media.tar.gz : {m.name!r}")
PY

  local verify_db="ergon_collective_verify_$(openssl rand -hex 4)"
  echo "Restauration non destructive dans une base temporaire ($verify_db)..."
  dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db \
    psql -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE \"$verify_db\";"
  trap 'dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db psql -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d postgres -c "DROP DATABASE IF EXISTS \"'"$verify_db"'\";" >/dev/null 2>&1 || true' EXIT
  local db_cid tmp_dump_in_container
  db_cid="$(dc ps -q db)"
  tmp_dump_in_container="/tmp/ergon_verify_${verify_db}.dump"
  docker cp "$bdir/database.dump" "${db_cid}:${tmp_dump_in_container}"
  docker exec -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" "$db_cid" \
    sh -c 'trap "rm -f \"$1\"" EXIT; chmod 600 "$1" && pg_restore -U "$2" -d "$3" --no-owner --no-privileges --single-transaction --exit-on-error "$1"' \
    -- "$tmp_dump_in_container" "$ERGON_COLLECTIVE_PG_ADMIN_USER" "$verify_db"
  dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db \
    psql -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d "$verify_db" -At -v ON_ERROR_STOP=1 \
    -c "SELECT 'users=' || count(*) FROM auth_user; SELECT 'reservations=' || count(*) FROM reservations_reservationdraft; SELECT 'events=' || count(*) FROM hahitantsoa_hahitantsoaeventdraft; SELECT 'documents=' || count(*) FROM documents_documentinstance;"
  echo "OK: vérification de restauration réussie (base de recette intacte)."
}

cmd_update_from_main() {
  require_tools
  load_env_safely
  echo "[1/3] Sauvegarde obligatoire avant mise à jour (conservation des données testeurs)..."
  cmd_backup
  echo "[2/3] Reconstruction et migrations idempotentes depuis $(git -C "$REPO_ROOT_REAL" rev-parse HEAD)..."
  dc build
  dc up -d --wait
  echo "[3/3] Contrôle du rôle runtime..."
  dc exec -T backend python /app/deploy/collective-uat/seed_collective.py --mode verify-runtime
  echo "OK: mise à jour terminée sans écraser les données des testeurs."
}

cmd_add_tester() {
  require_tools
  load_env_safely
  local username="" email="" first_name="" last_name="" role="commercial"
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --username) [ "$#" -ge 2 ] || { echo "ERROR: --username requiert une valeur." >&2; exit 2; }; username="$2"; shift 2 ;;
      --email) [ "$#" -ge 2 ] || { echo "ERROR: --email requiert une valeur." >&2; exit 2; }; email="$2"; shift 2 ;;
      --first-name) [ "$#" -ge 2 ] || { echo "ERROR: --first-name requiert une valeur." >&2; exit 2; }; first_name="$2"; shift 2 ;;
      --last-name) [ "$#" -ge 2 ] || { echo "ERROR: --last-name requiert une valeur." >&2; exit 2; }; last_name="$2"; shift 2 ;;
      --role) [ "$#" -ge 2 ] || { echo "ERROR: --role requiert une valeur." >&2; exit 2; }; role="$2"; shift 2 ;;
      *) echo "ERROR: option inconnue $1" >&2; exit 2 ;;
    esac
  done
  if [ -z "$username" ]; then
    echo "ERROR: --username requis." >&2
    exit 2
  fi
  if [ -L "$CREDS_FILE" ]; then
    echo "ERROR: $CREDS_FILE ne doit pas être un lien symbolique." >&2
    exit 2
  fi
  local pwd payload
  pwd="$(gen_tester_password)"
  payload="$(printf '{"password":"%s"}\n' "$pwd")"
  printf '%s\n' "$payload" | dc run -T --rm --no-deps \
    -e POSTGRES_USER="$ERGON_COLLECTIVE_PG_ADMIN_USER" \
    -e POSTGRES_PASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" \
    migrate python /app/deploy/collective-uat/seed_collective.py \
      --mode add-tester \
      --username "$username" \
      --email "$email" \
      --first-name "$first_name" \
      --last-name "$last_name" \
      --role "$role"

  cat >>"$CREDS_FILE" <<EOF

[Compte individuel — $role]
  Nom          : $first_name $last_name
  Identifiant  : $username
  Mot de passe : $pwd
EOF
  chmod 600 "$CREDS_FILE"
  echo "OK: compte individuel '$username' (rôle=$role) ajouté. Mot de passe enregistré uniquement dans $CREDS_FILE (chmod 0600)."
}

cmd_status() {
  require_tools
  load_env_safely
  echo "=== STATUT RECETTE COLLECTIVE ERP ERGON (HORS PRODUCTION) ==="
  echo "SHA dépôt        : $(git -C "$REPO_ROOT_REAL" rev-parse HEAD 2>/dev/null || echo unknown)"
  echo "Projet Compose   : $COMPOSE_PROJECT"
  echo "Configuration    : $ENV_FILE (mode $(stat -c '%a' "$ENV_FILE"))"
  echo "URL privée       : https://${COLLECTIVE_FQDN}:${COLLECTIVE_HTTPS_PORT} (écoute ${COLLECTIVE_BIND_IP}:${COLLECTIVE_HTTPS_PORT})"
  echo "TitanSign flags  : ENABLED=${TITANSIGN_ENABLED} CAPTURE=${TITANSIGN_EMPLOYEE_CAPTURE_ENABLED} SCAN=${TITANSIGN_PAPER_SCAN_ENABLED} FREEZE=${TITANSIGN_OPERATIONAL_FREEZE_ENABLED}"
  echo "Verrous sécurité : Wacom=false Externes=false Biométrie=false SaaS=false DEBUG=false"
  dc ps
}

SUBCMD="${1:-help}"
shift || true
case "$SUBCMD" in
  init-config) cmd_init_config ;;
  deploy-off) cmd_deploy_off ;;
  enable-titansign-internal) cmd_toggle_titansign "on" ;;
  disable-titansign) cmd_toggle_titansign "off" ;;
  update-from-main) cmd_update_from_main ;;
  add-tester) cmd_add_tester "$@" ;;
  backup) cmd_backup ;;
  restore-verify) cmd_restore_verify "${1:-}" ;;
  status) cmd_status ;;
  logs)
    require_tools
    load_env_safely
    dc logs --tail=100 "$@"
    ;;
  stop)
    require_tools
    load_env_safely
    dc stop
    echo "OK: recette collective arrêtée (données et volumes conservés)."
    ;;
  help|--help|-h) print_usage ;;
  *)
    echo "ERROR: commande inconnue '$SUBCMD'" >&2
    print_usage
    exit 2
    ;;
esac
