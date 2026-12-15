#!/usr/bin/env bash
set -Eeuo pipefail

# Ergon ERP isolated UAT launcher (OFF / ON / status / stop / reset).
# Stores ALL runtime state, private media, logs, and synthetic UAT secrets
# OUTSIDE the Git repository under ERGON_UAT_STATE_DIR (chmod 0700).

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)"
COMMON_REPO_ROOT="$REPO_ROOT"
if git -C "$REPO_ROOT" rev-parse --git-common-dir >/dev/null 2>&1; then
  COMMON_GIT_DIR="$(CDPATH= cd -- "$REPO_ROOT" && realpath -m "$(git rev-parse --git-common-dir)")"
  COMMON_REPO_ROOT="$(dirname -- "$COMMON_GIT_DIR")"
fi
if [ -x "$REPO_ROOT/.venv/bin/python" ]; then
  PYTHON_BIN="$REPO_ROOT/.venv/bin/python"
elif [ -x "$COMMON_REPO_ROOT/.venv/bin/python" ]; then
  PYTHON_BIN="$COMMON_REPO_ROOT/.venv/bin/python"
else
  PYTHON_BIN="$REPO_ROOT/.venv/bin/python"
fi
if [ -d "$REPO_ROOT/frontend/node_modules" ]; then
  FRONTEND_DIR="$REPO_ROOT/frontend"
elif [ -d "$COMMON_REPO_ROOT/frontend/node_modules" ]; then
  FRONTEND_DIR="$COMMON_REPO_ROOT/frontend"
else
  FRONTEND_DIR="$REPO_ROOT/frontend"
fi
COMPOSE_FILE="$SCRIPT_DIR/compose.uat.yaml"
SEED_SCRIPT="$SCRIPT_DIR/seed_uat.py"

STATE_DIR="${ERGON_UAT_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/ergon-uat}"
META_FILE="$STATE_DIR/instance.meta"
SECRETS_FILE="$STATE_DIR/secrets.env"
MODE_FILE="$STATE_DIR/mode.env"
CREDS_FILE="$STATE_DIR/credentials.txt"
MEDIA_DIR="$STATE_DIR/media"
PIDS_DIR="$STATE_DIR/pids"
LOGS_DIR="$STATE_DIR/logs"
STATE_MARKER="ergon-uat-managed-v1"
COMPOSE_PROJECT="ergon_uat_local"
UAT_DB_NAME="ergon_uat_erp"
UAT_ADMIN_USER="ergon_uat_migrator"
UAT_APP_USER="ergon_uat_app"

print_usage() {
  cat <<'USAGE'
Usage:
  bash deploy/uat/ergon-uat.sh <start-off|start-on|status|stop|reset [--confirm-uat-reset]>

Commands:
  start-off                  Démarre l'ERP UAT isolé avec TitanSign DÉSACTIVÉ (défaut recommandé).
  start-on                   Démarre l'ERP UAT isolé avec TitanSign interne ACTIVÉ (sans appel externe).
  status                     Affiche l'état des services, ports, rôles PostgreSQL, stockage et drapeaux.
  stop                       Arrêt non destructif des services UAT (préserve base, médias et comptes).
  reset --confirm-uat-reset  Réinitialise explicitement les seules ressources labellisées UAT.

Variables optionnelles:
  ERGON_UAT_STATE_DIR        Répertoire d'état privé hors dépôt Git (défaut: ~/.local/state/ergon-uat).
USAGE
}

require_tools() {
  for bin in docker openssl "$PYTHON_BIN" npm; do
    if ! command -v "$bin" >/dev/null 2>&1 && [ ! -x "$bin" ]; then
      echo "ERROR: outil requis introuvable: $bin" >&2
      exit 1
    fi
  done
  if [ ! -d "$FRONTEND_DIR/node_modules" ]; then
    echo "ERROR: dépendances frontend absentes ($FRONTEND_DIR/node_modules). Exécuter: npm --prefix frontend ci" >&2
    exit 1
  fi
  if ! docker compose version >/dev/null 2>&1; then
    echo "ERROR: 'docker compose' v2 est requis." >&2
    exit 1
  fi
}

validate_state_dir_safety() {
  local resolved
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
  resolved="$(realpath -m "$STATE_DIR")"
  local repo_real home_real
  repo_real="$(realpath -m "$REPO_ROOT")"
  home_real="$(realpath -m "$HOME")"
  if [ "$resolved" = "/" ] || [ "$resolved" = "$home_real" ] || [ "$resolved" = "/tmp" ]; then
    echo "ERROR: ERGON_UAT_STATE_DIR interdit: $resolved" >&2
    exit 1
  fi
  case "$resolved" in
    "$repo_real"|"$repo_real"/*)
      echo "ERROR: ERGON_UAT_STATE_DIR ne doit jamais résider dans le dépôt Git: $resolved" >&2
      exit 1
      ;;
  esac
}

find_free_port() {
  local start_port="$1"
  "$PYTHON_BIN" - "$start_port" <<'PY'
import socket, sys
port = int(sys.argv[1])
for candidate in range(port, port + 200):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if s.connect_ex(("127.0.0.1", candidate)) != 0:
            try:
                s.bind(("127.0.0.1", candidate))
                print(candidate)
                sys.exit(0)
            except OSError:
                continue
sys.exit(1)
PY
}

init_state_if_needed() {
  validate_state_dir_safety
  mkdir -p "$MEDIA_DIR" "$PIDS_DIR" "$LOGS_DIR"
  chmod 700 "$STATE_DIR" "$MEDIA_DIR" "$PIDS_DIR" "$LOGS_DIR"

  if [ ! -f "$META_FILE" ]; then
    local instance_id pg_port redis_port backend_port frontend_port
    instance_id="uat-$(openssl rand -hex 6)"
    pg_port="$(find_free_port "${ERGON_UAT_PG_PORT:-15432}")"
    redis_port="$(find_free_port "${ERGON_UAT_REDIS_PORT:-16379}")"
    backend_port="$(find_free_port "${ERGON_UAT_BACKEND_PORT:-18000}")"
    frontend_port="$(find_free_port "${ERGON_UAT_FRONTEND_PORT:-15173}")"
    umask 077
    cat >"$META_FILE" <<EOF
ERGON_UAT_STATE_MARKER=$STATE_MARKER
ERGON_UAT_INSTANCE_ID=$instance_id
ERGON_UAT_COMPOSE_PROJECT=${COMPOSE_PROJECT}_${instance_id//-/_}
ERGON_UAT_STATE_DIR=$(realpath -m "$STATE_DIR")
ERGON_UAT_REPO_ROOT=$(realpath -m "$REPO_ROOT")
ERGON_UAT_PG_PORT=$pg_port
ERGON_UAT_REDIS_PORT=$redis_port
ERGON_UAT_BACKEND_PORT=$backend_port
ERGON_UAT_FRONTEND_PORT=$frontend_port
ERGON_UAT_POSTGRES_DB=$UAT_DB_NAME
ERGON_UAT_POSTGRES_ADMIN_USER=$UAT_ADMIN_USER
ERGON_UAT_POSTGRES_APP_USER=$UAT_APP_USER
EOF
    chmod 600 "$META_FILE"
  fi

  if [ ! -f "$SECRETS_FILE" ]; then
    local dj_secret pg_admin_pw pg_app_pw redis_pw tenant_uuid wrap_key
    dj_secret="$(openssl rand -hex 48)"
    pg_admin_pw="UatAdm$(openssl rand -hex 16)"
    pg_app_pw="UatApp$(openssl rand -hex 16)"
    redis_pw="UatRed$(openssl rand -hex 16)"
    tenant_uuid="$("$PYTHON_BIN" -c 'import uuid; print(uuid.uuid4())')"
    wrap_key="uat-synth-key-$(openssl rand -hex 32)"
    umask 077
    cat >"$SECRETS_FILE" <<EOF
ERGON_UAT_DJANGO_SECRET_KEY=$dj_secret
ERGON_UAT_POSTGRES_ADMIN_PASSWORD=$pg_admin_pw
ERGON_UAT_POSTGRES_APP_PASSWORD=$pg_app_pw
ERGON_UAT_REDIS_PASSWORD=$redis_pw
ERGON_UAT_TITANSIGN_TENANT_ID=$tenant_uuid
ERGON_UAT_TITANSIGN_WRAPPING_KEY=$wrap_key
EOF
    chmod 600 "$SECRETS_FILE"
  fi

  if [ ! -f "$MODE_FILE" ]; then
    write_mode_env "off"
  fi
}

write_mode_env() {
  local mode="$1"
  umask 077
  if [ "$mode" = "on" ]; then
    cat >"$MODE_FILE" <<'EOF'
ERGON_UAT_MODE=on
TITANSIGN_ENABLED=true
TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=true
TITANSIGN_PAPER_SCAN_ENABLED=true
TITANSIGN_OPERATIONAL_FREEZE_ENABLED=true
EOF
  else
    cat >"$MODE_FILE" <<'EOF'
ERGON_UAT_MODE=off
TITANSIGN_ENABLED=false
TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=false
TITANSIGN_PAPER_SCAN_ENABLED=false
TITANSIGN_OPERATIONAL_FREEZE_ENABLED=false
EOF
  fi
  chmod 600 "$MODE_FILE"
}

load_state() {
  if [ ! -f "$META_FILE" ] || [ ! -f "$SECRETS_FILE" ] || [ ! -f "$MODE_FILE" ]; then
    return 1
  fi
  set -a
  # shellcheck disable=SC1090
  source "$META_FILE"
  # shellcheck disable=SC1090
  source "$SECRETS_FILE"
  # shellcheck disable=SC1090
  source "$MODE_FILE"
  set +a
  if [ "${ERGON_UAT_STATE_MARKER:-}" != "$STATE_MARKER" ]; then
    echo "ERROR: marqueur d'état UAT invalide dans $META_FILE" >&2
    exit 1
  fi
  return 0
}

is_managed_pid_running() {
  local pid_file="$1"
  local pattern="$2"
  if [ ! -f "$pid_file" ]; then
    return 1
  fi
  local pid
  pid="$(cat "$pid_file" 2>/dev/null || true)"
  if [ -z "$pid" ] || ! [[ "$pid" =~ ^[0-9]+$ ]]; then
    return 1
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    return 1
  fi
  if [ -r "/proc/$pid/cmdline" ] && tr '\0' ' ' <"/proc/$pid/cmdline" | grep -qF "$pattern"; then
    return 0
  fi
  return 1
}

stop_managed_pid() {
  local pid_file="$1"
  local pattern="$2"
  if is_managed_pid_running "$pid_file" "$pattern"; then
    local pid
    pid="$(cat "$pid_file")"
    kill "$pid" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      if ! kill -0 "$pid" 2>/dev/null; then
        break
      fi
      sleep 0.3
    done
    if kill -0 "$pid" 2>/dev/null; then
      kill -9 "$pid" 2>/dev/null || true
    fi
  fi
  rm -f "$pid_file"
}

export_django_common_env() {
  export ERGON_UAT_ISOLATED="1"
  export DJANGO_SETTINGS_MODULE="config.settings"
  export DJANGO_DEBUG="false"
  export DJANGO_SECRET_KEY="$ERGON_UAT_DJANGO_SECRET_KEY"
  export DJANGO_ALLOWED_HOSTS="127.0.0.1,localhost"
  export DJANGO_CSRF_TRUSTED_ORIGINS="http://127.0.0.1:${ERGON_UAT_FRONTEND_PORT},http://localhost:${ERGON_UAT_FRONTEND_PORT},http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}"
  export DJANGO_SECURE_SSL_REDIRECT="false"
  export DJANGO_SESSION_COOKIE_SECURE="false"
  export DJANGO_CSRF_COOKIE_SECURE="false"
  export POSTGRES_DB="$ERGON_UAT_POSTGRES_DB"
  export POSTGRES_HOST="127.0.0.1"
  export POSTGRES_PORT="$ERGON_UAT_PG_PORT"
  export REDIS_HOST="127.0.0.1"
  export REDIS_PORT="$ERGON_UAT_REDIS_PORT"
  export REDIS_PASSWORD="$ERGON_UAT_REDIS_PASSWORD"
  export DJANGO_MEDIA_ROOT="$MEDIA_DIR"
  export DJANGO_STATIC_ROOT="$STATE_DIR/staticfiles"
  export TITANSIGN_SCHEMA="titansign"
  export TITANSIGN_SINGLE_TENANT_ID="$ERGON_UAT_TITANSIGN_TENANT_ID"
  export TITANSIGN_EVIDENCE_WRAPPING_KEY="$ERGON_UAT_TITANSIGN_WRAPPING_KEY"
  export CONTRACT_SCAN_REVIEW_API_ENABLED="true"
  export CONTRACT_INITIAL_APPLICATION_API_ENABLED="true"
  export CONTRACT_AMENDMENT_API_ENABLED="true"
  # Explicitly guarantee zero real external providers / email calls.
  export EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"
}

wait_http_ok() {
  local url="$1"
  local label="$2"
  local retries="${3:-40}"
  for _ in $(seq 1 "$retries"); do
    if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 0.5
  done
  echo "ERROR: $label indisponible sur $url" >&2
  return 1
}

cmd_start() {
  local target_mode="$1"
  require_tools
  init_state_if_needed
  write_mode_env "$target_mode"
  load_state

  # Stop local app processes cleanly before mode switch/start (non-destructive).
  stop_managed_pid "$PIDS_DIR/backend.pid" "manage.py runserver 127.0.0.1:${ERGON_UAT_BACKEND_PORT}"
  stop_managed_pid "$PIDS_DIR/frontend.pid" "vite --host 127.0.0.1 --port ${ERGON_UAT_FRONTEND_PORT}"

  echo "[1/5] Démarrage PostgreSQL 17.10 & Redis 7.4.9 isolés (projet ${ERGON_UAT_COMPOSE_PROJECT})..."
  docker compose -p "$ERGON_UAT_COMPOSE_PROJECT" --env-file "$META_FILE" --env-file "$SECRETS_FILE" -f "$COMPOSE_FILE" up -d --wait

  echo "[2/5] Migration (rôle migrator) & provisionnement du rôle applicatif restreint (${ERGON_UAT_POSTGRES_APP_USER})..."
  (
    export_django_common_env
    export POSTGRES_USER="$ERGON_UAT_POSTGRES_ADMIN_USER"
    export POSTGRES_PASSWORD="$ERGON_UAT_POSTGRES_ADMIN_PASSWORD"
    "$PYTHON_BIN" "$SEED_SCRIPT" --mode bootstrap --credentials-file "$CREDS_FILE"
  )

  echo "[3/5] Qualification du rôle runtime restreint (${ERGON_UAT_POSTGRES_APP_USER}, NOSUPERUSER) sur public & titansign..."
  (
    export_django_common_env
    export POSTGRES_USER="$ERGON_UAT_POSTGRES_APP_USER"
    export POSTGRES_PASSWORD="$ERGON_UAT_POSTGRES_APP_PASSWORD"
    "$PYTHON_BIN" "$SEED_SCRIPT" --mode verify-runtime
  )

  echo "[4/5] Démarrage Backend Django (rôle ${ERGON_UAT_POSTGRES_APP_USER}, TitanSign=${ERGON_UAT_MODE})..."
  (
    export_django_common_env
    export POSTGRES_USER="$ERGON_UAT_POSTGRES_APP_USER"
    export POSTGRES_PASSWORD="$ERGON_UAT_POSTGRES_APP_PASSWORD"
    umask 077
    nohup "$PYTHON_BIN" "$REPO_ROOT/backend/manage.py" runserver \
      "127.0.0.1:${ERGON_UAT_BACKEND_PORT}" --noreload \
      >"$LOGS_DIR/backend.log" 2>&1 </dev/null &
    echo $! >"$PIDS_DIR/backend.pid"
  )
  wait_http_ok "http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}/healthz/" "Backend /healthz/" 40
  wait_http_ok "http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}/readyz/" "Backend /readyz/" 40

  echo "[5/5] Démarrage Frontend SPA (proxy /api -> 127.0.0.1:${ERGON_UAT_BACKEND_PORT})..."
  (
    cd "$FRONTEND_DIR"
    export VITE_BACKEND_ORIGIN="http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}"
    umask 077
    nohup ./node_modules/.bin/vite --host 127.0.0.1 --port "${ERGON_UAT_FRONTEND_PORT}" --strictPort \
      >"$LOGS_DIR/frontend.log" 2>&1 </dev/null &
    echo $! >"$PIDS_DIR/frontend.pid"
  )
  wait_http_ok "http://127.0.0.1:${ERGON_UAT_FRONTEND_PORT}/" "Frontend SPA" 40

  echo ""
  echo "============================================================"
  echo "ERP ERGON UAT ISOLÉ PRÊT (mode TitanSign: ${ERGON_UAT_MODE^^})"
  echo "============================================================"
  echo "URL de réception : http://127.0.0.1:${ERGON_UAT_FRONTEND_PORT}"
  echo "API interne      : http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}"
  echo "Base PostgreSQL  : 127.0.0.1:${ERGON_UAT_PG_PORT}/${ERGON_UAT_POSTGRES_DB} (runtime=${ERGON_UAT_POSTGRES_APP_USER})"
  echo "Stockage privé   : ${MEDIA_DIR} (mode $(stat -c '%a' "$MEDIA_DIR"))"
  echo "Identifiants     : fichier privé ${CREDS_FILE} (chmod 0600, hors dépôt)"
  echo "                   Lire en local : cat \"${CREDS_FILE}\""
  echo "============================================================"
}

cmd_status() {
  if ! load_state; then
    echo "STATUT UAT : NON INITIALISÉ (répertoire d'état absent : $STATE_DIR)"
    exit 0
  fi

  local be_state="STOPPED" fe_state="STOPPED" health_code="DOWN" ready_code="DOWN" ts_code="DOWN"
  if is_managed_pid_running "$PIDS_DIR/backend.pid" "manage.py runserver 127.0.0.1:${ERGON_UAT_BACKEND_PORT}"; then
    be_state="RUNNING (pid $(cat "$PIDS_DIR/backend.pid"))"
    health_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}/healthz/" || echo ERR)"
    ready_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}/readyz/" || echo ERR)"
    ts_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}/api/v1/signatures/status/" || echo ERR)"
  fi
  if is_managed_pid_running "$PIDS_DIR/frontend.pid" "vite --host 127.0.0.1 --port ${ERGON_UAT_FRONTEND_PORT}"; then
    fe_state="RUNNING (pid $(cat "$PIDS_DIR/frontend.pid"))"
  fi

  echo "=== STATUT ENVIRONNEMENT UAT ISOLÉ ERP ERGON ==="
  echo "Instance ID      : ${ERGON_UAT_INSTANCE_ID}"
  echo "Projet Compose   : ${ERGON_UAT_COMPOSE_PROJECT}"
  echo "Répertoire état  : ${ERGON_UAT_STATE_DIR} (mode $(stat -c '%a' "$STATE_DIR"))"
  echo "Stockage privé   : ${MEDIA_DIR} (mode $(stat -c '%a' "$MEDIA_DIR"))"
  echo "Drapeaux persist.: mode=${ERGON_UAT_MODE} TITANSIGN_ENABLED=${TITANSIGN_ENABLED} CAPTURE=${TITANSIGN_EMPLOYEE_CAPTURE_ENABLED} SCAN=${TITANSIGN_PAPER_SCAN_ENABLED} FREEZE=${TITANSIGN_OPERATIONAL_FREEZE_ENABLED}"
  echo "Rôles PostgreSQL : migrator=${ERGON_UAT_POSTGRES_ADMIN_USER} / runtime=${ERGON_UAT_POSTGRES_APP_USER} (NOSUPERUSER)"
  echo "Ports locaux     : PG=127.0.0.1:${ERGON_UAT_PG_PORT} Redis=127.0.0.1:${ERGON_UAT_REDIS_PORT} Backend=127.0.0.1:${ERGON_UAT_BACKEND_PORT} Frontend=127.0.0.1:${ERGON_UAT_FRONTEND_PORT}"
  echo "URL de réception : http://127.0.0.1:${ERGON_UAT_FRONTEND_PORT}"
  echo "Backend Django   : ${be_state} (/healthz=${health_code}, /readyz=${ready_code}, /api/v1/signatures/status=${ts_code})"
  echo "Frontend Vite    : ${fe_state}"
  echo "Identifiants     : ${CREDS_FILE} ($( [ -f "$CREDS_FILE" ] && echo "PRÉSENT, mode $(stat -c '%a' "$CREDS_FILE")" || echo "ABSENT" ))"
  echo "--- Conteneurs labellisés pour cette instance ---"
  docker ps -a \
    --filter "label=com.ergon.uat.managed=true" \
    --filter "label=com.ergon.uat.instance=${ERGON_UAT_INSTANCE_ID}" \
    --filter "label=com.ergon.uat.state_dir=${ERGON_UAT_STATE_DIR}" \
    --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
}

cmd_stop() {
  if ! load_state; then
    echo "Aucune instance UAT initialisée dans $STATE_DIR."
    exit 0
  fi
  echo "Arrêt non destructif de l'instance UAT ${ERGON_UAT_INSTANCE_ID}..."
  stop_managed_pid "$PIDS_DIR/frontend.pid" "vite --host 127.0.0.1 --port ${ERGON_UAT_FRONTEND_PORT}"
  stop_managed_pid "$PIDS_DIR/backend.pid" "manage.py runserver 127.0.0.1:${ERGON_UAT_BACKEND_PORT}"
  docker compose -p "$ERGON_UAT_COMPOSE_PROJECT" --env-file "$META_FILE" --env-file "$SECRETS_FILE" -f "$COMPOSE_FILE" stop
  echo "Arrêt terminé. Base PostgreSQL, médias privés et configuration persistée conservés."
}

cmd_reset() {
  local confirm="${1:-}"
  if [ "$confirm" != "--confirm-uat-reset" ]; then
    echo "REFUSÉ : la réinitialisation exige l'option explicite --confirm-uat-reset." >&2
    exit 2
  fi
  if ! load_state; then
    echo "Aucune instance UAT gérée détectée dans $STATE_DIR (rien supprimé)."
    exit 0
  fi

  # Double-check canonical path, ownership, and marker before ANY deletion.
  local owner_uid current_uid real_state
  owner_uid="$(stat -c '%u' "$STATE_DIR")"
  current_uid="$(id -u)"
  real_state="$(realpath -m "$STATE_DIR")"
  if [ "$owner_uid" != "$current_uid" ]; then
    echo "ERROR: $STATE_DIR n'appartient pas à l'utilisateur courant ($owner_uid != $current_uid)." >&2
    exit 1
  fi
  if [ "$real_state" != "$ERGON_UAT_STATE_DIR" ]; then
    echo "ERROR: incohérence de chemin d'état ($real_state != $ERGON_UAT_STATE_DIR)." >&2
    exit 1
  fi
  validate_state_dir_safety

  echo "Réinitialisation protégée de l'instance labellisée ${ERGON_UAT_INSTANCE_ID}..."
  stop_managed_pid "$PIDS_DIR/frontend.pid" "vite --host 127.0.0.1 --port ${ERGON_UAT_FRONTEND_PORT}"
  stop_managed_pid "$PIDS_DIR/backend.pid" "manage.py runserver 127.0.0.1:${ERGON_UAT_BACKEND_PORT}"

  # Verify containers/volumes/networks strictly via exact Docker labels (NEVER by name prefix).
  local cids vids nids
  cids="$(docker ps -aq \
    --filter "label=com.ergon.uat.managed=true" \
    --filter "label=com.ergon.uat.instance=${ERGON_UAT_INSTANCE_ID}" \
    --filter "label=com.ergon.uat.state_dir=${ERGON_UAT_STATE_DIR}")"
  if [ -n "$cids" ]; then
    # shellcheck disable=SC2086
    docker rm -f $cids >/dev/null
  fi

  vids="$(docker volume ls -q \
    --filter "label=com.ergon.uat.managed=true" \
    --filter "label=com.ergon.uat.instance=${ERGON_UAT_INSTANCE_ID}" \
    --filter "label=com.ergon.uat.state_dir=${ERGON_UAT_STATE_DIR}")"
  if [ -n "$vids" ]; then
    # shellcheck disable=SC2086
    docker volume rm $vids >/dev/null
  fi

  nids="$(docker network ls -q \
    --filter "label=com.ergon.uat.managed=true" \
    --filter "label=com.ergon.uat.instance=${ERGON_UAT_INSTANCE_ID}" \
    --filter "label=com.ergon.uat.state_dir=${ERGON_UAT_STATE_DIR}")"
  if [ -n "$nids" ]; then
    # shellcheck disable=SC2086
    docker network rm $nids >/dev/null || true
  fi

  rm -rf -- "$MEDIA_DIR" "$PIDS_DIR" "$LOGS_DIR" "$STATE_DIR/staticfiles" \
    "$META_FILE" "$SECRETS_FILE" "$MODE_FILE" "$CREDS_FILE"
  rmdir "$STATE_DIR" 2>/dev/null || true
  echo "Réinitialisation UAT terminée proprement (seules les ressources vérifiées de ${ERGON_UAT_INSTANCE_ID} ont été retirées)."
}

SUBCMD="${1:-help}"
shift || true
case "$SUBCMD" in
  start-off)
    cmd_start "off"
    ;;
  start-on)
    cmd_start "on"
    ;;
  status)
    cmd_status
    ;;
  stop)
    cmd_stop
    ;;
  reset)
    cmd_reset "${1:-}"
    ;;
  help|--help|-h)
    print_usage
    ;;
  *)
    echo "ERROR: commande inconnue '$SUBCMD'" >&2
    print_usage
    exit 2
    ;;
esac
