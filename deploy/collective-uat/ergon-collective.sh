#!/usr/bin/env bash
set -Eeuo pipefail

# Ergon ERP — Private Collective Reception Orchestrator (Non-Production).
#
# Resolves COL-F01..COL-F04:
# - COL-F01: Quiesced consistent backup window (stops app writers caddy/frontend/backend
#   with guaranteed restart trap) capturing atomic PostgreSQL custom dump + WAL LSN +
#   private media tar/sha256 + encrypted secrets/keyring/test-certs archive (AES-256-CBC
#   PBKDF2 via dedicated host backup.key) + MANIFEST.env + SHA256SUMS.
# - COL-F02: Full end-to-end non-destructive `restore-verify` decrypting secrets.tar.enc,
#   extracting media to isolated dir, restoring PG to temporary `ergon_collective_verify_*`
#   DB, verifying document/attachment media refs, RBAC accounts/permissions, historical
#   TitanSign evidence envelope decryption, and controlled Outbox resumption state.
# - COL-F03: Strict qualified `main` checkout verification (refuses dirty tree, unexpected
#   branch, or unapproved SHA), binds backend + frontend Docker images to exact ERGON_GIT_SHA,
#   and displays & verifies the live served SHA of both containers in `status`.
# - Security invariants: local Docker daemon check, forbids 0.0.0.0/:: and ports <1024,
#   zero host secret dir bind mounts into containers, TITANSIGN_ENABLED=false default.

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
COMPOSE_PROJECT="${ERGON_COLLECTIVE_COMPOSE_PROJECT:-ergon_collective_uat}"

CONFIG_DIR="${ERGON_COLLECTIVE_CONFIG_DIR:-/etc/ergon-collective-uat}"
if [ ! -w "$(dirname "$CONFIG_DIR")" ] && [ ! -d "$CONFIG_DIR" ] && [ -z "${ERGON_COLLECTIVE_CONFIG_DIR:-}" ]; then
  CONFIG_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/ergon-collective-uat"
fi
ENV_FILE="$CONFIG_DIR/collective.env"
BACKUP_KEY_FILE="$CONFIG_DIR/backup.key"
CREDS_FILE="$CONFIG_DIR/credentials.txt"
SEEDED_MARKER="$CONFIG_DIR/seeded.marker"
CERTS_DIR="$CONFIG_DIR/certs"
BACKUPS_ROOT="${ERGON_COLLECTIVE_BACKUP_ROOT:-$CONFIG_DIR/backups}"

ALLOWED_ENV_KEYS="COLLECTIVE_FQDN|COLLECTIVE_BIND_IP|COLLECTIVE_HTTPS_PORT|COLLECTIVE_ALLOWED_CIDRS|ERGON_COLLECTIVE_GIT_SHA|ERGON_COLLECTIVE_PG_DB|ERGON_COLLECTIVE_PG_ADMIN_USER|ERGON_COLLECTIVE_PG_APP_USER|ERGON_COLLECTIVE_DJANGO_SECRET_KEY|ERGON_COLLECTIVE_PG_ADMIN_PASSWORD|ERGON_COLLECTIVE_PG_APP_PASSWORD|ERGON_COLLECTIVE_REDIS_PASSWORD|ERGON_COLLECTIVE_TITANSIGN_TENANT_ID|ERGON_COLLECTIVE_TITANSIGN_WRAPPING_KEY|ERGON_COLLECTIVE_TITANSIGN_KEYRING_JSON|ERGON_COLLECTIVE_TITANSIGN_ACTIVE_KEY_REF|INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED|TITANSIGN_ENABLED|TITANSIGN_EMPLOYEE_CAPTURE_ENABLED|TITANSIGN_PAPER_SCAN_ENABLED|TITANSIGN_OPERATIONAL_FREEZE_ENABLED|TITANSIGN_REMOTE_SIGNING_ENABLED|TITANSIGN_PAPER_PADES_ENABLED"

print_usage() {
  cat <<'USAGE'
Usage:
  bash deploy/collective-uat/ergon-collective.sh <commande> [options]

Commandes :
  init-config                 Initialise la configuration, les secrets synthétiques et backup.key hors dépôt (0700/0600).
  deploy-off [--approved-sha <40-hex>]
                              Déploie depuis un checkout propre qualifié (main par défaut) avec TitanSign OFF.
  enable-titansign-internal   Active TitanSign interne uniquement (capture + scan papier) sans perte de données.
  disable-titansign           Désactive TitanSign sans perte de données.
  update-from-main [--approved-sha <40-hex>]
                              Sauvegarde cohérente quiescée + reconstruction depuis main qualifié + migrations (zéro perte).
  add-tester                  Crée un compte individuel employé (--username --role --first-name --last-name [--email]).
  backup                      Sauvegarde cohérente quiescée (PG + médias + secrets/clés chiffrés + LSN + SHA256SUMS).
  restore-verify <backup_dir> Vérification complète non destructive (PG temp + médias isolés + RBAC + déchiffrement TitanSign + Outbox).
  status                      Affiche SHA réellement servi (backend + frontend), santé, drapeaux TitanSign et conteneurs.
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
  for bin in docker openssl realpath stat sha256sum python3 tar git flock; do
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
      echo "ERROR: COLLECTIVE_BIND_IP ne doit pas écouter sur toutes les interfaces ($bind_ip)." >&2
      exit 2
      ;;
  esac
  if ! printf '%s\n' "$bind_ip" | grep -Eq '^[0-9a-fA-F.:]+$'; then
    echo "ERROR: COLLECTIVE_BIND_IP invalide : $bind_ip" >&2
    exit 2
  fi
  if ! printf '%s\n' "$https_port" | grep -Eq '^[0-9]+$' || [ "$https_port" -lt 1024 ] || [ "$https_port" -gt 65535 ]; then
    echo "ERROR: COLLECTIVE_HTTPS_PORT doit être un port non privilégié (1024..65535, jamais 80/443) : $https_port" >&2
    exit 2
  fi
  if ! printf '%s\n' "$allowed_cidrs" | grep -Eq '^[0-9a-fA-F.:/ ]+$'; then
    echo "ERROR: COLLECTIVE_ALLOWED_CIDRS invalide : $allowed_cidrs" >&2
    exit 2
  fi
}

# COL-F03: refuse dirty checkout, unexpected branch, or unapproved SHA.
verify_qualified_checkout() {
  local approved_sha="${1:-}"
  local head_sha branch_name dirty_out

  if ! git -C "$REPO_ROOT_REAL" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    echo "ERROR: $REPO_ROOT_REAL n'est pas un dépôt Git valide." >&2
    exit 2
  fi
  dirty_out="$(git -C "$REPO_ROOT_REAL" status --porcelain)"
  if [ -n "$dirty_out" ]; then
    echo "ERROR: COL-F03 — checkout Git sale refusé pour déploiement/mise à jour :" >&2
    printf '%s\n' "$dirty_out" >&2
    exit 2
  fi
  head_sha="$(git -C "$REPO_ROOT_REAL" rev-parse HEAD)"
  branch_name="$(git -C "$REPO_ROOT_REAL" symbolic-ref --short -q HEAD || echo DETACHED)"

  if [ -n "$approved_sha" ]; then
    if ! printf '%s\n' "$approved_sha" | grep -Eq '^[0-9a-f]{40}$'; then
      echo "ERROR: COL-F03 — --approved-sha doit être un SHA-1 complet de 40 caractères hexadécimaux." >&2
      exit 2
    fi
    if [ "$head_sha" != "$approved_sha" ]; then
      echo "ERROR: COL-F03 — HEAD ($head_sha) != --approved-sha ($approved_sha)." >&2
      exit 2
    fi
  else
    if [ "$branch_name" != "main" ]; then
      echo "ERROR: COL-F03 — branche inattendue '$branch_name' (attendu 'main', ou passer --approved-sha <40-hex> explicitement)." >&2
      exit 2
    fi
    if git -C "$REPO_ROOT_REAL" rev-parse --verify refs/remotes/origin/main >/dev/null 2>&1; then
      local origin_main_sha
      origin_main_sha="$(git -C "$REPO_ROOT_REAL" rev-parse refs/remotes/origin/main)"
      if [ "$head_sha" != "$origin_main_sha" ]; then
        echo "ERROR: COL-F03 — main local ($head_sha) diverge de origin/main ($origin_main_sha). Exécuter git pull --ff-only origin main." >&2
        exit 2
      fi
    fi
  fi
  VERIFIED_GIT_SHA="$head_sha"
  export ERGON_COLLECTIVE_GIT_SHA="$head_sha"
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
    local key="${line%%=*}"
    local val="${line#*=}"
    if ! printf '%s\n' "$key" | grep -Eq "^(${ALLOWED_ENV_KEYS})$"; then
      echo "ERROR: clé non autorisée '$key' dans $ENV_FILE" >&2
      exit 2
    fi
    if [ "$key" = "ERGON_COLLECTIVE_TITANSIGN_KEYRING_JSON" ]; then
      if [ -n "$val" ] && ! python3 -c 'import json,sys; json.loads(sys.argv[1])' "$val" >/dev/null 2>&1; then
        echo "ERROR: ERGON_COLLECTIVE_TITANSIGN_KEYRING_JSON invalide dans $ENV_FILE" >&2
        exit 2
      fi
    else
      if [ -n "$val" ] && ! printf '%s\n' "$val" | grep -Eq '^[A-Za-z0-9._:/,@+ -]+$'; then
        echo "ERROR: valeur suspecte ou invalide pour '$key' dans $ENV_FILE" >&2
        exit 2
      fi
    fi
    printf -v "$key" '%s' "$val"
  done <"$ENV_FILE"
  validate_network_settings "$COLLECTIVE_FQDN" "$COLLECTIVE_BIND_IP" "$COLLECTIVE_HTTPS_PORT" "$COLLECTIVE_ALLOWED_CIDRS"
}

ensure_backup_key() {
  if [ -L "$BACKUP_KEY_FILE" ]; then
    echo "ERROR: $BACKUP_KEY_FILE ne doit pas être un lien symbolique." >&2
    exit 2
  fi
  if [ ! -f "$BACKUP_KEY_FILE" ]; then
    openssl rand -hex 32 >"$BACKUP_KEY_FILE"
    chmod 600 "$BACKUP_KEY_FILE"
  fi
  local uid mode
  uid="$(stat -c '%u' "$BACKUP_KEY_FILE")"
  mode="$(stat -c '%a' "$BACKUP_KEY_FILE")"
  if [ "$uid" != "$(id -u)" ] || [ "$mode" != "600" ]; then
    echo "ERROR: $BACKUP_KEY_FILE doit appartenir à l'utilisateur courant en mode 600." >&2
    exit 2
  fi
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
    ensure_backup_key
    echo "INFO: configuration déjà présente ($ENV_FILE) — aucune clé régénérée."
    exit 0
  fi

  local fqdn bind_ip https_port allowed_cidrs dj_secret pg_adm_pw pg_app_pw redis_pw tenant_uuid wrap_key
  fqdn="${COLLECTIVE_FQDN:-recette.ergon.lan}"
  bind_ip="${COLLECTIVE_BIND_IP:-127.0.0.1}"
  https_port="${COLLECTIVE_HTTPS_PORT:-8443}"
  allowed_cidrs="${COLLECTIVE_ALLOWED_CIDRS:-127.0.0.1/32 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10}"
  validate_network_settings "$fqdn" "$bind_ip" "$https_port" "$allowed_cidrs"

  mkdir -m 700 -p "$CONFIG_DIR" "$BACKUPS_ROOT" "$CERTS_DIR"
  chmod 700 "$CONFIG_DIR" "$BACKUPS_ROOT" "$CERTS_DIR"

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
  ensure_backup_key
  echo "OK: configuration recette collective initialisée dans $ENV_FILE (chmod 0600, backup.key chmod 0600, TitanSign=OFF par défaut)."
}

parse_approved_sha_opt() {
  APPROVED_SHA_ARG=""
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --approved-sha)
        [ "$#" -ge 2 ] || { echo "ERROR: --approved-sha requiert une valeur." >&2; exit 2; }
        APPROVED_SHA_ARG="$2"
        shift 2
        ;;
      *)
        echo "ERROR: option inconnue $1" >&2
        exit 2
        ;;
    esac
  done
}

cmd_deploy_off() {
  parse_approved_sha_opt "$@"
  require_tools
  load_env_safely
  ensure_backup_key
  verify_qualified_checkout "$APPROVED_SHA_ARG"

  set_env_key ERGON_COLLECTIVE_GIT_SHA "$VERIFIED_GIT_SHA"
  set_env_key TITANSIGN_ENABLED false
  set_env_key TITANSIGN_EMPLOYEE_CAPTURE_ENABLED false
  set_env_key TITANSIGN_PAPER_SCAN_ENABLED false
  set_env_key TITANSIGN_OPERATIONAL_FREEZE_ENABLED false
  load_env_safely
  export ERGON_COLLECTIVE_GIT_SHA="$VERIFIED_GIT_SHA"

  echo "[1/4] Construction des images Gunicorn + SPA statique Caddy HTTPS alignées au SHA ${VERIFIED_GIT_SHA}..."
  if [ "${ERGON_COLLECTIVE_SKIP_BUILD:-0}" != "1" ]; then
    dc build --build-arg ERGON_GIT_SHA="$VERIFIED_GIT_SHA"
  fi

  echo "[2/4] Démarrage DB, Redis, migrations et services (TitanSign OFF)..."
  if [ "${ERGON_COLLECTIVE_SKIP_BUILD:-0}" = "1" ]; then
    dc up -d --no-build --pull=never --wait
  else
    dc up -d --wait
  fi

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
    local backend_cid tmp_host tmp_cont
    backend_cid="$(dc ps -q backend)"
    tmp_host="$(mktemp "$CONFIG_DIR/.seed-payload-XXXXXX")"
    chmod 600 "$tmp_host"
    printf '%s\n' "$seed_json" >"$tmp_host"
    tmp_cont="/tmp/ergon_seed_$(openssl rand -hex 6).json"
    docker cp "$tmp_host" "${backend_cid}:${tmp_cont}"
    rm -f "$tmp_host"
    docker exec -u 0 \
      -e POSTGRES_USER="$ERGON_COLLECTIVE_PG_ADMIN_USER" \
      -e POSTGRES_PASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" \
      -e ERGON_COLLECTIVE_PG_APP_USER="$ERGON_COLLECTIVE_PG_APP_USER" \
      "$backend_cid" sh -c 'trap "rm -f \"$1\"" EXIT; chmod 600 "$1" && python /app/deploy/collective-uat/seed_collective.py --mode seed-initial <"$1"' -- "$tmp_cont"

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
    printf 'SEEDED_AT=%s\nSEEDED_SHA=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$VERIFIED_GIT_SHA" >"$SEEDED_MARKER"
    chmod 600 "$SEEDED_MARKER"
  else
    echo "[3/4] Instance déjà peuplée (conservation intégrale des dossiers créés par les employés)."
  fi

  echo "[4/4] Vérification du rôle runtime PostgreSQL restreint (${ERGON_COLLECTIVE_PG_APP_USER}, NOSUPERUSER)..."
  dc exec -T backend python /app/deploy/collective-uat/seed_collective.py --mode verify-runtime

  echo ""
  echo "OK: Recette collective déployée en mode TitanSign OFF (SHA=${VERIFIED_GIT_SHA})."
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

# COL-F01: Quiesced consistent backup window (app writers stopped with guaranteed restart trap)
# + encrypted secrets/keyring/certs archive (AES-256-CBC PBKDF2).
_BACKUP_WAS_RUNNING="0"
_BACKUP_STAGE_SEC=""
_BACKUP_RESUMED="0"

cmd_backup() {
  require_tools
  load_env_safely
  ensure_backup_key
  mkdir -m 700 -p "$BACKUPS_ROOT"
  chmod 700 "$BACKUPS_ROOT"

  _BACKUP_WAS_RUNNING="0"
  _BACKUP_STAGE_SEC=""
  _BACKUP_RESUMED="0"
  local ts bdir backend_cid edge_cid served_sha edge_sha
  ts="$(date -u +%Y%m%dT%H%M%SZ)-$(openssl rand -hex 3)"
  bdir="$BACKUPS_ROOT/collective-backup-$ts"
  if [ -e "$bdir" ] || [ -L "$bdir" ]; then
    echo "ERROR: dossier de sauvegarde déjà existant : $bdir" >&2
    exit 2
  fi
  mkdir -m 700 -p "$bdir"
  chmod 700 "$bdir"

  backend_cid="$(dc ps -aq backend)"
  edge_cid="$(dc ps -aq edge)"
  served_sha="$(docker inspect --format '{{index .Config.Labels "com.ergon.collective_uat.git_sha"}}' "$backend_cid")"
  edge_sha="$(docker inspect --format '{{index .Config.Labels "com.ergon.collective_uat.git_sha"}}' "$edge_cid")"
  if ! [[ "$served_sha" =~ ^[0-9a-f]{40}$ ]] || [ "$served_sha" != "$edge_sha" ]; then
    echo "ERROR: impossible d’attribuer la sauvegarde au même SHA backend et edge." >&2
    exit 1
  fi
  if [ -n "$(dc ps -q --status running backend 2>/dev/null || true)" ]; then
    _BACKUP_WAS_RUNNING="1"
  fi

  resume_writers() {
    if [ "${_BACKUP_WAS_RUNNING:-0}" = "1" ] && [ "${_BACKUP_RESUMED:-0}" = "0" ]; then
      _BACKUP_RESUMED="1"
      echo "[quiesce] Redémarrage garanti des services applicatifs (backend, edge)..."
      dc up -d --no-build --no-recreate --wait backend edge
    fi
  }
  cleanup_backup() {
    local status=$?
    if [ -n "${_BACKUP_STAGE_SEC:-}" ]; then
      rm -rf -- "${_BACKUP_STAGE_SEC}"
      _BACKUP_STAGE_SEC=""
    fi
    if ! resume_writers; then
      status=1
    fi
    exit "$status"
  }
  trap cleanup_backup EXIT

  local quiesced_at resumed_at
  quiesced_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if [ "${_BACKUP_WAS_RUNNING:-0}" = "1" ]; then
    echo "[1/5] Mise en quiescence des écrivains applicatifs (arrêt temporaire edge, backend — db/redis actifs)..."
    dc stop edge backend >/dev/null
  else
    echo "[1/5] Écrivains applicatifs déjà arrêtés (fenêtre sans écritures confirmée)."
  fi

  echo "[2/5] Sauvegarde PostgreSQL ($ERGON_COLLECTIVE_PG_DB) + LSN & compteurs cohérents..."
  local pg_lsn db_counts
  pg_lsn="$(dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db \
    psql -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d "$ERGON_COLLECTIVE_PG_DB" -At -v ON_ERROR_STOP=1 \
    -c "SELECT pg_current_wal_lsn()::text;")"
  db_counts="$(dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db \
    psql -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d "$ERGON_COLLECTIVE_PG_DB" -At -F '=' -v ON_ERROR_STOP=1 -c "
WITH counts AS (
  SELECT 'COUNT_USERS' AS k, COALESCE((SELECT count(*) FROM auth_user), 0)::bigint AS v
  UNION ALL
  SELECT 'COUNT_RESERVATIONS', COALESCE((SELECT count(*) FROM reservations_reservationdraft), 0)::bigint
  UNION ALL
  SELECT 'COUNT_EVENTS', COALESCE((SELECT count(*) FROM hahitantsoa_hahitantsoaeventdraft), 0)::bigint
  UNION ALL
  SELECT 'COUNT_DOCUMENTS', COALESCE((SELECT count(*) FROM documents_documentinstance), 0)::bigint
  UNION ALL
  SELECT 'COUNT_TITANSIGN_ROWS', COALESCE((
    SELECT sum((xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text::bigint)
    FROM information_schema.tables
    WHERE table_schema = 'titansign' AND table_type = 'BASE TABLE'
  ), 0)::bigint
)
SELECT k, v FROM counts ORDER BY k;
")"
  dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db \
    pg_dump -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d "$ERGON_COLLECTIVE_PG_DB" -Fc -Z6 --no-owner --no-acl \
    >"$bdir/database.dump"
  chmod 600 "$bdir/database.dump"
  if [ ! -s "$bdir/database.dump" ]; then
    echo "ERROR: database.dump vide après pg_dump." >&2
    exit 1
  fi

  echo "[3/5] Sauvegarde quiescée des médias privés + empreintes individuelles..."
  local media_vol
  media_vol="${COMPOSE_PROJECT}_collective_media_data"
  docker run --rm --entrypoint sh -v "${media_vol}:/media:ro" redis:7.4.9-alpine \
    -c 'cd /media && find . -type f | LC_ALL=C sort | while IFS= read -r rel; do sha256sum -- "$rel"; done' \
    >"$bdir/media.sha256"
  chmod 600 "$bdir/media.sha256"
  docker run --rm --entrypoint sh -v "${media_vol}:/media:ro" redis:7.4.9-alpine \
    -c 'tar -C /media -czf - .' >"$bdir/media.tar.gz"
  chmod 600 "$bdir/media.tar.gz"
  if [ ! -s "$bdir/media.tar.gz" ]; then
    echo "ERROR: media.tar.gz vide après archivage." >&2
    exit 1
  fi

  echo "[4/5] Chiffrement protégé des secrets, clés versionnées, références tenant et certificats de test..."
  _BACKUP_STAGE_SEC="$(mktemp -d "$CONFIG_DIR/.backup-sec-XXXXXX")"
  chmod 700 "$_BACKUP_STAGE_SEC"
  cp -p "$ENV_FILE" "$_BACKUP_STAGE_SEC/collective.env"
  chmod 600 "$_BACKUP_STAGE_SEC/collective.env"
  for opt in credentials.txt seeded.marker; do
    if [ -f "$CONFIG_DIR/$opt" ] && [ ! -L "$CONFIG_DIR/$opt" ]; then
      cp -p "$CONFIG_DIR/$opt" "$_BACKUP_STAGE_SEC/$opt"
      chmod 600 "$_BACKUP_STAGE_SEC/$opt"
    fi
  done
  if [ -d "$CERTS_DIR" ] && [ ! -L "$CERTS_DIR" ]; then
    cp -a "$CERTS_DIR" "$_BACKUP_STAGE_SEC/certs"
  fi
  docker cp "$edge_cid:/data/caddy/pki/authorities/local" "$_BACKUP_STAGE_SEC/caddy-local-ca"
  test -s "$_BACKUP_STAGE_SEC/caddy-local-ca/root.crt"
  test -s "$_BACKUP_STAGE_SEC/caddy-local-ca/root.key"
  openssl verify -CAfile "$_BACKUP_STAGE_SEC/caddy-local-ca/root.crt" "$_BACKUP_STAGE_SEC/caddy-local-ca/intermediate.crt" >/dev/null
  local secrets_sha
  secrets_sha="$(sha256sum "$_BACKUP_STAGE_SEC/collective.env" | awk '{print $1}')"
  tar -C "$_BACKUP_STAGE_SEC" -cf - . | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass "file:$BACKUP_KEY_FILE" -out "$bdir/secrets.tar.enc"
  chmod 600 "$bdir/secrets.tar.enc"
  rm -rf "$_BACKUP_STAGE_SEC"
  _BACKUP_STAGE_SEC=""

  local media_count
  media_count="$(wc -l <"$bdir/media.sha256" | tr -d ' ')"

  resume_writers
  trap - EXIT
  resumed_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

  cat >"$bdir/MANIFEST.env" <<EOF
BACKUP_FORMAT=ergon-collective-quiesced-v2
CONSISTENCY_MODE=quiesced_app_writers_stopped
QUIESCED_AT=$quiesced_at
RESUMED_AT=$resumed_at
PG_WAL_LSN=$pg_lsn
SERVED_GIT_SHA=$served_sha
SECRETS_SHA256=$secrets_sha
SECRETS_ENCRYPTION=openssl-aes-256-cbc-pbkdf2-200000
COUNT_MEDIA_FILES=$media_count
CADDY_LOCAL_CA=present
$db_counts
EOF
  chmod 600 "$bdir/MANIFEST.env"

  echo "[5/5] Empreintes SHA256SUMS (intégrité de stockage — complémentaire à la quiescence)..."
  (
    cd "$bdir"
    sha256sum -- database.dump media.tar.gz media.sha256 secrets.tar.enc MANIFEST.env >SHA256SUMS
    chmod 600 SHA256SUMS
    sha256sum -c SHA256SUMS
  )
  echo "OK: sauvegarde cohérente quiescée créée et vérifiée : $bdir (LSN=${pg_lsn}, media=${media_count}, secrets chiffrés)."
}

# COL-F02: Complete non-destructive restore verification (DB + isolated media + RBAC + TitanSign decryption + Outbox)
cmd_restore_verify() {
  local bdir="${1:-}"
  if [ -z "$bdir" ] || [ -L "$bdir" ] || [ ! -d "$bdir" ]; then
    echo "ERROR: spécifier un dossier de sauvegarde standard valide." >&2
    exit 2
  fi
  require_tools
  load_env_safely
  ensure_backup_key
  validate_external_dir "$bdir" "backup_dir"

  if [ -L "$bdir/SHA256SUMS" ] || [ ! -f "$bdir/SHA256SUMS" ]; then
    echo "ERROR: SHA256SUMS absent ou lien symbolique dans $bdir." >&2
    exit 2
  fi
  for req in database.dump media.tar.gz media.sha256 secrets.tar.enc MANIFEST.env; do
    if ! grep -Fq "  $req" "$bdir/SHA256SUMS"; then
      echo "ERROR: artefact obligatoire non couvert par SHA256SUMS : $req" >&2
      exit 2
    fi
  done
  (cd "$bdir" && sha256sum -c SHA256SUMS)

  local verify_work verify_media verify_sec verify_db db_cid tmp_dump
  verify_work="$(mktemp -d "$CONFIG_DIR/.restore-verify-XXXXXX")"
  verify_media="$verify_work/media"
  verify_sec="$verify_work/secrets"
  mkdir -m 700 -p "$verify_media" "$verify_sec"
  chmod 755 "$verify_work" "$verify_media"
  verify_db="ergon_collective_verify_$(openssl rand -hex 4)"
  db_cid="$(dc ps -q db)"
  if [ -z "$db_cid" ]; then
    echo "ERROR: conteneur PostgreSQL de recette collective arrêté." >&2
    rm -rf "$verify_work"
    exit 2
  fi

  cleanup_verify() {
    local db_to_drop="$1" work_to_remove="$2" cleanup_rc=0
    dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db \
      psql -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d postgres \
      -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS \"${db_to_drop}\";" >/dev/null || cleanup_rc=$?
    rm -rf -- "$work_to_remove" || cleanup_rc=$?
    return "$cleanup_rc"
  }
  local cleanup_command
  printf -v cleanup_command 'cleanup_verify %q %q' "$verify_db" "$verify_work"
  trap "$cleanup_command" EXIT

  echo "[1/4] Déchiffrement et vérification des secrets / clés versionnées sauvegardés..."
  openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass "file:$BACKUP_KEY_FILE" -in "$bdir/secrets.tar.enc" \
    | tar -C "$verify_sec" -xf -
  if [ ! -f "$verify_sec/collective.env" ]; then
    echo "ERROR: collective.env absent de secrets.tar.enc." >&2
    exit 1
  fi
  local exp_sec_sha act_sec_sha
  exp_sec_sha="$(grep '^SECRETS_SHA256=' "$bdir/MANIFEST.env" | cut -d= -f2)"
  act_sec_sha="$(sha256sum "$verify_sec/collective.env" | awk '{print $1}')"
  if [ "$act_sec_sha" != "$exp_sec_sha" ]; then
    echo "ERROR: empreinte collective.env déchiffré divergente ($act_sec_sha != $exp_sec_sha)." >&2
    exit 1
  fi

  if grep -qx 'CADDY_LOCAL_CA=present' "$bdir/MANIFEST.env"; then
    test -s "$verify_sec/caddy-local-ca/root.key"
    openssl verify -CAfile "$verify_sec/caddy-local-ca/root.crt" "$verify_sec/caddy-local-ca/intermediate.crt" >/dev/null
  fi

  echo "[2/4] Validation anti-tar-slip, extraction isolée et contrôle SHA-256 des médias..."
  python3 - "$bdir/media.tar.gz" "$verify_media" <<'PY'
import os, sys, tarfile
from pathlib import Path

dest = Path(sys.argv[2]).resolve()
with tarfile.open(sys.argv[1], "r:gz") as tf:
    members = tf.getmembers()
    for m in members:
        if m.name in (".", "./"):
            continue
        if m.name.startswith("/") or ".." in Path(m.name).parts:
            raise SystemExit(f"ERROR: chemin dangereux dans media.tar.gz : {m.name!r}")
        if m.issym() or m.islnk() or m.ischr() or m.isblk() or m.isfifo():
            raise SystemExit(f"ERROR: entrée spéciale/lien interdite dans media.tar.gz : {m.name!r}")
        target = (dest / m.name).resolve()
        if target != dest and dest not in target.parents:
            raise SystemExit(f"ERROR: évasion détectée : {m.name!r}")
    for m in members:
        if m.name in (".", "./"):
            continue
        if m.isdir():
            (dest / m.name).mkdir(parents=True, exist_ok=True)
            os.chmod(dest / m.name, 0o755)
        elif m.isfile():
            out = dest / m.name
            out.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            assert src is not None
            with open(out, "wb") as f:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
            os.chmod(out, 0o644)
PY
  if [ -s "$bdir/media.sha256" ]; then
    (cd "$verify_media" && sha256sum -c "$bdir/media.sha256" >/dev/null)
  fi

  echo "[3/4] Restauration atomique dans base temporaire isolée ($verify_db)..."
  dc exec -T -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" db \
    psql -U "$ERGON_COLLECTIVE_PG_ADMIN_USER" -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE \"$verify_db\";"
  tmp_dump="/tmp/ergon_verify_${verify_db}.dump"
  docker cp "$bdir/database.dump" "${db_cid}:${tmp_dump}"
  docker exec -e PGPASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" "$db_cid" \
    sh -c 'trap "rm -f \"$1\"" EXIT; chmod 600 "$1" && pg_restore -U "$2" -d "$3" --no-owner --no-privileges --single-transaction --exit-on-error "$1"' \
    -- "$tmp_dump" "$ERGON_COLLECTIVE_PG_ADMIN_USER" "$verify_db"

  echo "[4/4] Vérification intégrale (références docs, RBAC, déchiffrement preuves TitanSign, reprise Outbox)..."
  local manifest_json
  manifest_json="$(python3 - "$bdir/MANIFEST.env" <<'PY'
import json, sys
data = {}
with open(sys.argv[1], "r", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if "=" in line:
            k, v = line.split("=", 1)
            data[k] = v
print(json.dumps(data))
PY
)"
  # Extract historical tenant & wrapping key from decrypted backup collective.env
  local bk_tenant bk_wrap bk_keyring bk_active
  bk_tenant="$(grep '^ERGON_COLLECTIVE_TITANSIGN_TENANT_ID=' "$verify_sec/collective.env" | cut -d= -f2-)"
  bk_wrap="$(grep '^ERGON_COLLECTIVE_TITANSIGN_WRAPPING_KEY=' "$verify_sec/collective.env" | cut -d= -f2- || true)"
  bk_keyring="$(grep '^ERGON_COLLECTIVE_TITANSIGN_KEYRING_JSON=' "$verify_sec/collective.env" | cut -d= -f2- || true)"
  bk_active="$(grep '^ERGON_COLLECTIVE_TITANSIGN_ACTIVE_KEY_REF=' "$verify_sec/collective.env" | cut -d= -f2- || true)"

  # Run isolated verification inside a disposable container populated via docker cp (zero host bind-mount fragility)
  local verify_cid backend_img internal_net
  backend_img="$(docker inspect --format '{{.Config.Image}}' "$(dc ps -q backend 2>/dev/null || dc ps -aq migrate | head -n 1)")"
  internal_net="${COMPOSE_PROJECT}_collective_internal"
  verify_cid="$(docker create \
    --user 0 \
    --network "$internal_net" \
    -e ERGON_COLLECTIVE_ISOLATED=1 \
    -e DJANGO_SETTINGS_MODULE=config.settings \
    -e DJANGO_DEBUG=false \
    -e DJANGO_SECRET_KEY="$ERGON_COLLECTIVE_DJANGO_SECRET_KEY" \
    -e DJANGO_ALLOWED_HOSTS="${COLLECTIVE_FQDN},127.0.0.1,localhost" \
    -e POSTGRES_DB="$verify_db" \
    -e POSTGRES_HOST=db \
    -e POSTGRES_PORT=5432 \
    -e POSTGRES_USER="$ERGON_COLLECTIVE_PG_ADMIN_USER" \
    -e POSTGRES_PASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" \
    -e REDIS_HOST=redis \
    -e REDIS_PORT=6379 \
    -e REDIS_PASSWORD="$ERGON_COLLECTIVE_REDIS_PASSWORD" \
    -e TITANSIGN_SCHEMA=titansign \
    -e TITANSIGN_SINGLE_TENANT_ID="$bk_tenant" \
    -e TITANSIGN_EVIDENCE_WRAPPING_KEY="$bk_wrap" \
    -e TITANSIGN_EVIDENCE_KEYRING_JSON="$bk_keyring" \
    -e TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="$bk_active" \
    --entrypoint sh \
    "$backend_img" -c 'python /app/deploy/collective-uat/seed_collective.py --mode verify-restore --restored-media-dir /tmp/restored-media </tmp/manifest.json')"
  remove_verify_helper() {
    local cid="$1"
    if [ "$(docker inspect --format '{{.State.Running}}' "$cid")" = true ]; then
      docker stop "$cid" >/dev/null
    fi
    docker rm "$cid" >/dev/null
  }
  trap "remove_verify_helper $verify_cid || true; $cleanup_command" EXIT
  printf '%s\n' "$manifest_json" >"$verify_work/manifest.json"
  docker cp "$verify_media" "${verify_cid}:/tmp/restored-media"
  docker cp "$verify_work/manifest.json" "${verify_cid}:/tmp/manifest.json"
  local start_rc=0 verify_rc
  docker start -a "$verify_cid" || start_rc=$?
  verify_rc="$(docker inspect --format '{{.State.ExitCode}}' "$verify_cid")"
  if [ "$start_rc" != 0 ] && [ "$verify_rc" = 0 ]; then verify_rc="$start_rc"; fi
  remove_verify_helper "$verify_cid"
  trap "$cleanup_command" EXIT
  if [ "$verify_rc" != "0" ]; then
    echo "ERROR: verify-restore a échoué (exit=$verify_rc)." >&2
    exit "$verify_rc"
  fi

  cleanup_verify "$verify_db" "$verify_work"
  trap - EXIT
  echo "OK: COL-F02 vérification complète de restauration réussie (base de recette intacte, temporaires nettoyés)."
}

cmd_update_from_main() {
  parse_approved_sha_opt "$@"
  require_tools
  load_env_safely
  ensure_backup_key
  verify_qualified_checkout "$APPROVED_SHA_ARG"

  echo "[1/3] Sauvegarde cohérente quiescée obligatoire avant mise à jour (conservation des données testeurs)..."
  cmd_backup
  echo "[2/3] Reconstruction alignée au SHA ${VERIFIED_GIT_SHA} et migrations forward-only..."
  set_env_key ERGON_COLLECTIVE_GIT_SHA "$VERIFIED_GIT_SHA"
  load_env_safely
  export ERGON_COLLECTIVE_GIT_SHA="$VERIFIED_GIT_SHA"
  if [ "${ERGON_COLLECTIVE_SKIP_BUILD:-0}" != "1" ]; then
    dc build --build-arg ERGON_GIT_SHA="$VERIFIED_GIT_SHA"
    dc up -d --wait
  else
    dc up -d --no-build --pull=never --wait
  fi
  echo "[3/3] Contrôle du rôle runtime et de la concordance SHA..."
  dc exec -T backend python /app/deploy/collective-uat/seed_collective.py --mode verify-runtime
  cmd_status
  echo "OK: mise à jour vers ${VERIFIED_GIT_SHA} terminée sans écraser les données des testeurs."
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
  local backend_cid tmp_host tmp_cont
  backend_cid="$(dc ps -q backend)"
  if [ -z "$backend_cid" ]; then
    echo "ERROR: service backend arrêté ; démarrez la pile avant d'ajouter un testeur." >&2
    exit 2
  fi
  tmp_host="$(mktemp "$CONFIG_DIR/.tester-payload-XXXXXX")"
  chmod 600 "$tmp_host"
  printf '%s\n' "$payload" >"$tmp_host"
  tmp_cont="/tmp/ergon_tester_$(openssl rand -hex 6).json"
  docker cp "$tmp_host" "${backend_cid}:${tmp_cont}"
  rm -f "$tmp_host"
  docker exec -u 0 \
    -e POSTGRES_USER="$ERGON_COLLECTIVE_PG_ADMIN_USER" \
    -e POSTGRES_PASSWORD="$ERGON_COLLECTIVE_PG_ADMIN_PASSWORD" \
    -e ERGON_COLLECTIVE_PG_APP_USER="$ERGON_COLLECTIVE_PG_APP_USER" \
    "$backend_cid" sh -c 'trap "rm -f \"$1\"" EXIT; chmod 600 "$1" && python /app/deploy/collective-uat/seed_collective.py --mode add-tester --username "$2" --email "$3" --first-name "$4" --last-name "$5" --role "$6" <"$1"' \
    -- "$tmp_cont" "$username" "$email" "$first_name" "$last_name" "$role"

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
  local repo_sha repo_branch repo_dirty be_sha fe_sha sha_match="INCONNU"
  repo_sha="$(git -C "$REPO_ROOT_REAL" rev-parse HEAD 2>/dev/null || echo unknown)"
  repo_branch="$(git -C "$REPO_ROOT_REAL" symbolic-ref --short -q HEAD 2>/dev/null || echo DETACHED)"
  repo_dirty="$( [ -n "$(git -C "$REPO_ROOT_REAL" status --porcelain 2>/dev/null)" ] && echo dirty || echo clean )"
  be_sha="$(dc exec -T backend cat /app/BUILD_SHA 2>/dev/null | tr -d '\r\n' || echo STOPPED)"
  fe_sha="$(dc exec -T edge cat /srv/frontend/build-meta.json 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin).get("git_sha","?"))' 2>/dev/null || echo STOPPED)"
  if [ "$be_sha" != "STOPPED" ] && [ "$fe_sha" != "STOPPED" ]; then
    if [[ "$be_sha" =~ ^[0-9a-f]{40}$ ]] && [ "$be_sha" = "$fe_sha" ] && [ "$be_sha" = "${ERGON_COLLECTIVE_GIT_SHA:-}" ]; then
      sha_match="ALIGNÉ ($be_sha)"
    else
      sha_match="DIVERGENCE CRITIQUE (attendu=${ERGON_COLLECTIVE_GIT_SHA:-inconnu})"
    fi
  fi

  echo "=== STATUT RECETTE COLLECTIVE ERP ERGON (HORS PRODUCTION) ==="
  echo "Checkout local   : ${repo_sha} (branche=${repo_branch}, état=${repo_dirty})"
  echo "SHA servi live   : ${sha_match}"
  echo "  Backend image  : ${be_sha}"
  echo "  Frontend image : ${fe_sha}"
  echo "Projet Compose   : $COMPOSE_PROJECT"
  echo "Configuration    : $ENV_FILE (mode $(stat -c '%a' "$ENV_FILE"))"
  echo "URL privée       : https://${COLLECTIVE_FQDN}:${COLLECTIVE_HTTPS_PORT} (écoute ${COLLECTIVE_BIND_IP}:${COLLECTIVE_HTTPS_PORT})"
  echo "TitanSign flags  : ENABLED=${TITANSIGN_ENABLED} CAPTURE=${TITANSIGN_EMPLOYEE_CAPTURE_ENABLED} SCAN=${TITANSIGN_PAPER_SCAN_ENABLED} FREEZE=${TITANSIGN_OPERATIONAL_FREEZE_ENABLED}"
  echo "Verrous sécurité : Wacom=false Externes=false Biométrie=false SaaS=false DEBUG=false"
  dc ps
  [[ "$sha_match" == "ALIGNÉ ("* ]]
}

SUBCMD="${1:-help}"
shift || true
case "$SUBCMD" in
  deploy-off|enable-titansign-internal|disable-titansign|update-from-main|add-tester|backup|restore-verify|stop)
    require_tools
    validate_external_dir "$CONFIG_DIR" "ERGON_COLLECTIVE_CONFIG_DIR"
    [ -d "$CONFIG_DIR" ] || { echo "ERROR: désigner une configuration collective initialisée." >&2; exit 2; }
    check_no_symlinks_on_path "$CONFIG_DIR/.operation.lock"
    exec 9>>"$CONFIG_DIR/.operation.lock"
    flock -n 9 || { echo "ERROR: une opération collective est déjà en cours." >&2; exit 2; }
    ;;
esac
case "$SUBCMD" in
  init-config) cmd_init_config ;;
  deploy-off) cmd_deploy_off "$@" ;;
  enable-titansign-internal) cmd_toggle_titansign "on" ;;
  disable-titansign) cmd_toggle_titansign "off" ;;
  update-from-main) cmd_update_from_main "$@" ;;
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
