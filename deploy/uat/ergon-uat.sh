#!/usr/bin/env bash
set -Eeuo pipefail

# Ergon ERP isolated UAT launcher (OFF / ON / status / stop / reset).
# Stores ALL runtime state, private media, logs, and synthetic UAT secrets
# OUTSIDE the Git repository under ERGON_UAT_STATE_DIR (chmod 0700).
#
# Security & integrity invariants:
# - Validates ERGON_UAT_STATE_DIR (canonical path, ownership, permissions, no symlinks,
#   no collision with foreign directories) BEFORE any mkdir/chmod/write.
# - Parses state files strictly as KEY=VALUE (never executes arbitrary shell via source).
# - Verifies local Docker daemon context (refuses remote tcp/ssh/http DOCKER_HOST/context).
# - Identifies managed processes by PID + UID + cmdline + instance environment markers.
# - Serves backend AND frontend exclusively from the SAME Git checkout / SHA.
# - Separates initial demo seeding from subsequent restarts and OFF->ON transitions.

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)"
REPO_ROOT_REAL="$(realpath -e "$REPO_ROOT")"
COMMON_REPO_ROOT="$REPO_ROOT_REAL"
if git -C "$REPO_ROOT_REAL" rev-parse --git-common-dir >/dev/null 2>&1; then
  COMMON_GIT_DIR="$(CDPATH= cd -- "$REPO_ROOT_REAL" && realpath -e "$(git rev-parse --git-common-dir)")"
  COMMON_REPO_ROOT="$(dirname -- "$COMMON_GIT_DIR")"
fi

if [ -x "$REPO_ROOT_REAL/.venv/bin/python" ]; then
  PYTHON_BIN="$REPO_ROOT_REAL/.venv/bin/python"
elif [ -x "$COMMON_REPO_ROOT/.venv/bin/python" ]; then
  PYTHON_BIN="$COMMON_REPO_ROOT/.venv/bin/python"
else
  PYTHON_BIN="$REPO_ROOT_REAL/.venv/bin/python"
fi

# Frontend source code MUST always come from the exact same Git checkout as backend.
FRONTEND_DIR="$REPO_ROOT_REAL/frontend"
COMPOSE_FILE="$SCRIPT_DIR/compose.uat.yaml"
SEED_SCRIPT="$SCRIPT_DIR/seed_uat.py"

STATE_DIR="${ERGON_UAT_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/ergon-uat}"
META_FILE="$STATE_DIR/instance.meta"
SECRETS_FILE="$STATE_DIR/secrets.env"
MODE_FILE="$STATE_DIR/mode.env"
SEEDED_MARKER="$STATE_DIR/seeded.marker"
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
  status                     Affiche SHA du candidat, état des services, ports, rôles PG, stockage et drapeaux.
  stop                       Arrêt non destructif des services UAT (préserve base, dossiers, médias et comptes).
  reset --confirm-uat-reset  Réinitialise explicitement les seules ressources vérifiées et labellisées UAT.

Variables optionnelles:
  ERGON_UAT_STATE_DIR        Répertoire d'état privé hors dépôt Git (défaut: ~/.local/state/ergon-uat).
USAGE
}

current_git_sha() {
  git -C "$REPO_ROOT_REAL" rev-parse HEAD 2>/dev/null || echo "unknown"
}

current_git_dirty_tag() {
  if [ -n "$(git -C "$REPO_ROOT_REAL" status --porcelain 2>/dev/null)" ]; then
    echo "dirty"
  else
    echo "clean"
  fi
}

require_local_docker_daemon() {
  if [ -n "${DOCKER_HOST:-}" ]; then
    case "$DOCKER_HOST" in
      unix:///*|npipe:////./pipe/*)
        ;;
      *)
        echo "ERROR: DOCKER_HOST distant interdit pour UAT local ($DOCKER_HOST)." >&2
        exit 2
        ;;
    esac
  fi
  if [ -n "${DOCKER_TLS_VERIFY:-}" ] && [ "$DOCKER_TLS_VERIFY" != "0" ]; then
    echo "ERROR: DOCKER_TLS_VERIFY actif détecté ; refus de cibler un daemon distant/production." >&2
    exit 2
  fi
  local ctx endpoint
  ctx="$(docker context show 2>/dev/null || true)"
  endpoint="$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
  case "$endpoint" in
    unix:///*|npipe:////./pipe/*)
      ;;
    *)
      echo "ERROR: contexte Docker non local refusé (context=${ctx:-?}, endpoint=${endpoint:-?})." >&2
      exit 2
      ;;
  esac
}

ensure_compatible_frontend_deps() {
  if [ -L "$FRONTEND_DIR/node_modules" ]; then
    local lock_here lock_common
    lock_here="$(sha256sum "$FRONTEND_DIR/package-lock.json" 2>/dev/null | awk '{print $1}')"
    lock_common="$(sha256sum "$COMMON_REPO_ROOT/frontend/package-lock.json" 2>/dev/null | awk '{print $1}')"
    if [ -z "$lock_here" ] || [ "$lock_here" != "$lock_common" ] || [ ! -x "$FRONTEND_DIR/node_modules/.bin/vite" ]; then
      echo "ERROR: lien node_modules obsolète ou package-lock.json divergent ; supprimer le lien et exécuter: npm --prefix \"$FRONTEND_DIR\" ci" >&2
      exit 2
    fi
    return 0
  fi
  if [ -x "$FRONTEND_DIR/node_modules/.bin/vite" ]; then
    return 0
  fi
  if [ "$COMMON_REPO_ROOT" != "$REPO_ROOT_REAL" ] && [ -x "$COMMON_REPO_ROOT/frontend/node_modules/.bin/vite" ]; then
    local lock_here lock_common
    lock_here="$(sha256sum "$FRONTEND_DIR/package-lock.json" 2>/dev/null | awk '{print $1}')"
    lock_common="$(sha256sum "$COMMON_REPO_ROOT/frontend/package-lock.json" 2>/dev/null | awk '{print $1}')"
    if [ -n "$lock_here" ] && [ "$lock_here" = "$lock_common" ] \
      && git -C "$REPO_ROOT_REAL" check-ignore -q frontend/node_modules; then
      echo "INFO: réutilisation des dépendances compatibles node_modules (package-lock.json SHA-256 identique) ; code source servi depuis $FRONTEND_DIR"
      ln -s "$COMMON_REPO_ROOT/frontend/node_modules" "$FRONTEND_DIR/node_modules"
      return 0
    fi
    echo "ERROR: frontend/package-lock.json diffère du dépôt principal ; installer les dépendances locales avec: npm --prefix \"$FRONTEND_DIR\" ci" >&2
    exit 2
  fi
  echo "ERROR: dépendances frontend absentes dans $FRONTEND_DIR/node_modules (exécuter: npm --prefix \"$FRONTEND_DIR\" ci)." >&2
  exit 2
}

require_tools() {
  for bin in docker openssl "$PYTHON_BIN" realpath stat curl; do
    if ! command -v "$bin" >/dev/null 2>&1 && [ ! -x "$bin" ]; then
      echo "ERROR: outil requis introuvable: $bin" >&2
      exit 1
    fi
  done
  if ! docker compose version >/dev/null 2>&1; then
    echo "ERROR: 'docker compose' v2 est requis." >&2
    exit 1
  fi
  require_local_docker_daemon
  ensure_compatible_frontend_deps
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
      echo "ERROR: lien symbolique interdit dans le chemin d'état UAT : $cur" >&2
      exit 2
    fi
  done
}

# Strictly read-only safe KEY=VALUE parser (never executes shell commands via source).
load_kv_file_safely() {
  local file_path="$1"
  local allowed_keys_regex="$2"
  local current_uid file_uid file_mode line key val

  if [ ! -f "$file_path" ] || [ -L "$file_path" ]; then
    echo "ERROR: fichier d'état UAT absent ou invalide (lien symbolique interdit) : $file_path" >&2
    exit 2
  fi
  current_uid="$(id -u)"
  file_uid="$(stat -c '%u' "$file_path")"
  file_mode="$(stat -c '%a' "$file_path")"
  if [ "$file_uid" != "$current_uid" ]; then
    echo "ERROR: $file_path n'appartient pas à l'utilisateur courant ($file_uid != $current_uid)." >&2
    exit 2
  fi
  if [ "$file_mode" != "600" ]; then
    echo "ERROR: permissions trop permissives sur $file_path (mode $file_mode, attendu 600)." >&2
    exit 2
  fi

  while IFS= read -r line || [ -n "$line" ]; do
    [ -z "$line" ] && continue
    if ! printf '%s\n' "$line" | grep -Eq '^[A-Z][A-Z0-9_]*=[A-Za-z0-9._:/,@+-]+$'; then
      echo "ERROR: ligne invalide ou suspecte détectée dans $file_path" >&2
      exit 2
    fi
    key="${line%%=*}"
    val="${line#*=}"
    if ! printf '%s\n' "$key" | grep -Eq "^(${allowed_keys_regex})$"; then
      echo "ERROR: clé non autorisée '$key' dans $file_path" >&2
      exit 2
    fi
    printf -v "$key" '%s' "$val"
    export "$key"
  done <"$file_path"
}

META_ALLOWED_KEYS="ERGON_UAT_STATE_MARKER|ERGON_UAT_INSTANCE_ID|ERGON_UAT_COMPOSE_PROJECT|ERGON_UAT_STATE_DIR|ERGON_UAT_REPO_ROOT|ERGON_UAT_PG_PORT|ERGON_UAT_REDIS_PORT|ERGON_UAT_BACKEND_PORT|ERGON_UAT_FRONTEND_PORT|ERGON_UAT_POSTGRES_DB|ERGON_UAT_POSTGRES_ADMIN_USER|ERGON_UAT_POSTGRES_APP_USER"
SECRETS_ALLOWED_KEYS="ERGON_UAT_DJANGO_SECRET_KEY|ERGON_UAT_POSTGRES_ADMIN_PASSWORD|ERGON_UAT_POSTGRES_APP_PASSWORD|ERGON_UAT_REDIS_PASSWORD|ERGON_UAT_TITANSIGN_TENANT_ID|ERGON_UAT_TITANSIGN_WRAPPING_KEY"
MODE_ALLOWED_KEYS="ERGON_UAT_MODE|TITANSIGN_ENABLED|TITANSIGN_EMPLOYEE_CAPTURE_ENABLED|TITANSIGN_PAPER_SCAN_ENABLED|TITANSIGN_OPERATIONAL_FREEZE_ENABLED"

# Performs ALL safety validations BEFORE any mkdir, chmod, or filesystem mutation.
validate_state_dir_safety() {
  local require_existing="${1:-0}"
  if [ -z "$STATE_DIR" ]; then
    echo "ERROR: ERGON_UAT_STATE_DIR ne peut pas être vide." >&2
    exit 2
  fi
  case "$STATE_DIR" in
    /*) ;;
    *)
      echo "ERROR: ERGON_UAT_STATE_DIR doit être un chemin absolu : $STATE_DIR" >&2
      exit 2
      ;;
  esac
  case "/$STATE_DIR/" in
    */../*)
      echo "ERROR: composant '..' interdit dans ERGON_UAT_STATE_DIR : $STATE_DIR" >&2
      exit 2
      ;;
  esac

  check_no_symlinks_on_path "$STATE_DIR"

  local resolved home_real
  resolved="$(realpath -m "$STATE_DIR")"
  home_real="$(realpath -m "$HOME")"

  case "$resolved" in
    /|/tmp|/var|/var/tmp|/etc|/usr|/root|"$home_real")
      echo "ERROR: ERGON_UAT_STATE_DIR interdit (répertoire système ou HOME) : $resolved" >&2
      exit 2
      ;;
    /etc/*|/usr/*|/bin/*|/sbin/*|/lib/*|/proc/*|/sys/*|/dev/*)
      echo "ERROR: ERGON_UAT_STATE_DIR interdit dans un répertoire système : $resolved" >&2
      exit 2
      ;;
  esac
  case "$resolved" in
    "$REPO_ROOT_REAL"|"$REPO_ROOT_REAL"/*|"$COMMON_REPO_ROOT"|"$COMMON_REPO_ROOT"/*)
      echo "ERROR: ERGON_UAT_STATE_DIR ne doit jamais résider dans le dépôt Git : $resolved" >&2
      exit 2
      ;;
  esac

  if [ -e "$STATE_DIR" ] || [ -L "$STATE_DIR" ]; then
    if [ -L "$STATE_DIR" ] || [ ! -d "$STATE_DIR" ]; then
      echo "ERROR: $STATE_DIR existe mais n'est pas un répertoire standard." >&2
      exit 2
    fi
    local owner_uid current_uid dir_mode
    owner_uid="$(stat -c '%u' "$STATE_DIR")"
    current_uid="$(id -u)"
    dir_mode="$(stat -c '%a' "$STATE_DIR")"
    if [ "$owner_uid" != "$current_uid" ]; then
      echo "ERROR: $STATE_DIR n'appartient pas à l'utilisateur courant ($owner_uid != $current_uid)." >&2
      exit 2
    fi
    if [ "$dir_mode" != "700" ]; then
      echo "ERROR: répertoire existant $STATE_DIR refusé (permissions $dir_mode, attendu 700)." >&2
      exit 2
    fi
    # Refuse silently adopting any non-empty foreign directory lacking a valid UAT marker.
    if [ -n "$(ls -A "$STATE_DIR" 2>/dev/null)" ]; then
      if [ ! -f "$META_FILE" ] || [ -L "$META_FILE" ]; then
        echo "ERROR: répertoire non vide non reconnu comme instance UAT (absent : $META_FILE). Aucune mutation effectuée." >&2
        exit 2
      fi
      load_kv_file_safely "$META_FILE" "$META_ALLOWED_KEYS"
      if [ "${ERGON_UAT_STATE_MARKER:-}" != "$STATE_MARKER" ]; then
        echo "ERROR: marqueur d'état UAT invalide dans $META_FILE." >&2
        exit 2
      fi
      if [ "${ERGON_UAT_STATE_DIR:-}" != "$resolved" ]; then
        echo "ERROR: chemin d'état incohérent dans $META_FILE (${ERGON_UAT_STATE_DIR:-?} != $resolved)." >&2
        exit 2
      fi
      if [ "${ERGON_UAT_REPO_ROOT:-}" != "$REPO_ROOT_REAL" ]; then
        echo "ERROR: cette instance UAT appartient à un autre dépôt/worktree (${ERGON_UAT_REPO_ROOT:-?} != $REPO_ROOT_REAL)." >&2
        exit 2
      fi
    elif [ "$require_existing" = "1" ]; then
      echo "ERROR: $STATE_DIR est vide et ne contient aucune instance UAT gérée." >&2
      exit 2
    fi
  elif [ "$require_existing" = "1" ]; then
    return 1
  fi
  return 0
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
  # Validate everything BEFORE creating or touching any directory!
  validate_state_dir_safety 0
  if [ ! -d "$STATE_DIR" ]; then
    mkdir -m 700 -p "$STATE_DIR"
  fi
  mkdir -m 700 -p "$MEDIA_DIR" "$PIDS_DIR" "$LOGS_DIR"
  chmod 700 "$STATE_DIR" "$MEDIA_DIR" "$PIDS_DIR" "$LOGS_DIR"

  if [ ! -f "$META_FILE" ]; then
    local instance_id pg_port redis_port backend_port frontend_port resolved_state
    instance_id="uat-$(openssl rand -hex 6)"
    resolved_state="$(realpath -e "$STATE_DIR")"
    pg_port="$(find_free_port "${ERGON_UAT_PG_PORT:-15432}")"
    redis_port="$(find_free_port "${ERGON_UAT_REDIS_PORT:-16379}")"
    backend_port="$(find_free_port "${ERGON_UAT_BACKEND_PORT:-18000}")"
    frontend_port="$(find_free_port "${ERGON_UAT_FRONTEND_PORT:-15173}")"
    umask 077
    cat >"$META_FILE" <<EOF
ERGON_UAT_STATE_MARKER=$STATE_MARKER
ERGON_UAT_INSTANCE_ID=$instance_id
ERGON_UAT_COMPOSE_PROJECT=${COMPOSE_PROJECT}_${instance_id//-/_}
ERGON_UAT_STATE_DIR=$resolved_state
ERGON_UAT_REPO_ROOT=$REPO_ROOT_REAL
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
  if [ ! -e "$STATE_DIR" ] && [ ! -L "$STATE_DIR" ]; then
    return 1
  fi
  validate_state_dir_safety 1
  load_kv_file_safely "$META_FILE" "$META_ALLOWED_KEYS"
  load_kv_file_safely "$SECRETS_FILE" "$SECRETS_ALLOWED_KEYS"
  load_kv_file_safely "$MODE_FILE" "$MODE_ALLOWED_KEYS"
  if ! printf '%s\n' "${ERGON_UAT_INSTANCE_ID:-}" | grep -Eq '^uat-[0-9a-f]{12}$'; then
    echo "ERROR: ERGON_UAT_INSTANCE_ID invalide dans $META_FILE" >&2
    exit 2
  fi
  local expected_project="${COMPOSE_PROJECT}_${ERGON_UAT_INSTANCE_ID//-/_}"
  if [ "${ERGON_UAT_COMPOSE_PROJECT:-}" != "$expected_project" ]; then
    echo "ERROR: ERGON_UAT_COMPOSE_PROJECT incohérent dans $META_FILE" >&2
    exit 2
  fi
  return 0
}

is_managed_pid_running() {
  local pid_file="$1"
  local cmd_pattern="$2"
  if [ ! -f "$pid_file" ] || [ -L "$pid_file" ]; then
    return 1
  fi
  local pid current_uid proc_uid
  pid="$(cat "$pid_file" 2>/dev/null || true)"
  if [ -z "$pid" ] || ! [[ "$pid" =~ ^[0-9]+$ ]]; then
    return 1
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    return 1
  fi
  current_uid="$(id -u)"
  proc_uid="$(stat -c '%u' "/proc/$pid" 2>/dev/null || echo -1)"
  if [ "$proc_uid" != "$current_uid" ]; then
    return 1
  fi
  if [ ! -r "/proc/$pid/cmdline" ] || [ ! -r "/proc/$pid/environ" ]; then
    return 1
  fi
  local cmdline
  cmdline="$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null || true)"
  if [[ "$cmdline" != *"$cmd_pattern"* ]]; then
    return 1
  fi
  if ! grep -qzxF "ERGON_UAT_PROC_INSTANCE=${ERGON_UAT_INSTANCE_ID}" "/proc/$pid/environ"; then
    return 1
  fi
  if ! grep -qzxF "ERGON_UAT_PROC_STATE_DIR=${ERGON_UAT_STATE_DIR}" "/proc/$pid/environ"; then
    return 1
  fi
  return 0
}

stop_managed_pid() {
  local pid_file="$1"
  local cmd_pattern="$2"
  if is_managed_pid_running "$pid_file" "$cmd_pattern"; then
    local pid
    pid="$(cat "$pid_file")"
    kill "$pid" 2>/dev/null || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      if ! kill -0 "$pid" 2>/dev/null; then
        break
      fi
      sleep 0.3
    done
    if kill -0 "$pid" 2>/dev/null && is_managed_pid_running "$pid_file" "$cmd_pattern"; then
      kill -9 "$pid" 2>/dev/null || true
    fi
  fi
  rm -f "$pid_file"
}

export_django_common_env() {
  export ERGON_UAT_ISOLATED="1"
  export ERGON_UAT_PROC_INSTANCE="$ERGON_UAT_INSTANCE_ID"
  export ERGON_UAT_PROC_STATE_DIR="$ERGON_UAT_STATE_DIR"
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

verify_docker_resource_labels() {
  local kind="$1"
  local resource_id="$2"
  local labels_out
  case "$kind" in
    container)
      labels_out="$(docker inspect --format '{{index .Config.Labels "com.ergon.uat.managed"}}|{{index .Config.Labels "com.ergon.uat.instance"}}|{{index .Config.Labels "com.ergon.uat.state_dir"}}|{{index .Config.Labels "com.ergon.uat.repo_root"}}' "$resource_id")"
      ;;
    volume)
      labels_out="$(docker volume inspect --format '{{index .Labels "com.ergon.uat.managed"}}|{{index .Labels "com.ergon.uat.instance"}}|{{index .Labels "com.ergon.uat.state_dir"}}|{{index .Labels "com.ergon.uat.repo_root"}}' "$resource_id")"
      ;;
    network)
      labels_out="$(docker network inspect --format '{{index .Labels "com.ergon.uat.managed"}}|{{index .Labels "com.ergon.uat.instance"}}|{{index .Labels "com.ergon.uat.state_dir"}}|{{index .Labels "com.ergon.uat.repo_root"}}' "$resource_id")"
      ;;
    *)
      return 1
      ;;
  esac
  local expected="true|${ERGON_UAT_INSTANCE_ID}|${ERGON_UAT_STATE_DIR}|${ERGON_UAT_REPO_ROOT}"
  [ "$labels_out" = "$expected" ]
}

cmd_start() {
  local target_mode="$1"
  require_tools
  init_state_if_needed
  write_mode_env "$target_mode"
  load_state

  local candidate_sha dirty_tag
  candidate_sha="$(current_git_sha)"
  dirty_tag="$(current_git_dirty_tag)"

  stop_managed_pid "$PIDS_DIR/backend.pid" "manage.py runserver 127.0.0.1:${ERGON_UAT_BACKEND_PORT}"
  stop_managed_pid "$PIDS_DIR/frontend.pid" "vite --host 127.0.0.1 --port ${ERGON_UAT_FRONTEND_PORT}"

  echo "[1/5] Démarrage PostgreSQL 17.10 & Redis 7.4.9 isolés (projet ${ERGON_UAT_COMPOSE_PROJECT})..."
  docker compose -p "$ERGON_UAT_COMPOSE_PROJECT" --env-file "$META_FILE" --env-file "$SECRETS_FILE" -f "$COMPOSE_FILE" up -d --wait

  echo "[2/5] Migrations (rôle migrator) & privilèges du rôle applicatif restreint (${ERGON_UAT_POSTGRES_APP_USER})..."
  (
    export_django_common_env
    export POSTGRES_USER="$ERGON_UAT_POSTGRES_ADMIN_USER"
    export POSTGRES_PASSWORD="$ERGON_UAT_POSTGRES_ADMIN_PASSWORD"
    "$PYTHON_BIN" "$SEED_SCRIPT" --mode migrate
    if [ ! -f "$SEEDED_MARKER" ]; then
      echo "      Peuplement initial des données synthétiques et des 5 comptes UAT..."
      "$PYTHON_BIN" "$SEED_SCRIPT" --mode seed-initial --credentials-file "$CREDS_FILE"
      umask 077
      cat >"$SEEDED_MARKER" <<EOF
SEEDED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
SEEDED_SHA=$candidate_sha
EOF
      chmod 600 "$SEEDED_MARKER"
    else
      echo "      Instance déjà peuplée (conservation intégrale des dossiers et données des testeurs)."
    fi
  )

  echo "[3/5] Qualification du rôle runtime restreint (${ERGON_UAT_POSTGRES_APP_USER}, NOSUPERUSER) sur public & titansign..."
  (
    export_django_common_env
    export POSTGRES_USER="$ERGON_UAT_POSTGRES_APP_USER"
    export POSTGRES_PASSWORD="$ERGON_UAT_POSTGRES_APP_PASSWORD"
    "$PYTHON_BIN" "$SEED_SCRIPT" --mode verify-runtime
  )

  echo "[4/5] Démarrage Backend Django (rôle ${ERGON_UAT_POSTGRES_APP_USER}, TitanSign=${ERGON_UAT_MODE}, SHA=${candidate_sha:0:12})..."
  (
    export_django_common_env
    export POSTGRES_USER="$ERGON_UAT_POSTGRES_APP_USER"
    export POSTGRES_PASSWORD="$ERGON_UAT_POSTGRES_APP_PASSWORD"
    umask 077
    nohup "$PYTHON_BIN" "$REPO_ROOT_REAL/backend/manage.py" runserver \
      "127.0.0.1:${ERGON_UAT_BACKEND_PORT}" --noreload \
      >"$LOGS_DIR/backend.log" 2>&1 </dev/null &
    echo $! >"$PIDS_DIR/backend.pid"
  )
  wait_http_ok "http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}/healthz/" "Backend /healthz/" 40
  wait_http_ok "http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}/readyz/" "Backend /readyz/" 40

  echo "[5/5] Démarrage Frontend SPA depuis $FRONTEND_DIR (proxy /api -> 127.0.0.1:${ERGON_UAT_BACKEND_PORT}, SHA=${candidate_sha:0:12})..."
  (
    cd "$FRONTEND_DIR"
    export ERGON_UAT_PROC_INSTANCE="$ERGON_UAT_INSTANCE_ID"
    export ERGON_UAT_PROC_STATE_DIR="$ERGON_UAT_STATE_DIR"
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
  echo "Candidat Git     : ${candidate_sha} (${dirty_tag}, backend=frontend=${REPO_ROOT_REAL})"
  echo "URL de réception : http://127.0.0.1:${ERGON_UAT_FRONTEND_PORT}"
  echo "API interne      : http://127.0.0.1:${ERGON_UAT_BACKEND_PORT}"
  echo "Base PostgreSQL  : 127.0.0.1:${ERGON_UAT_PG_PORT}/${ERGON_UAT_POSTGRES_DB} (runtime=${ERGON_UAT_POSTGRES_APP_USER})"
  echo "Stockage privé   : ${MEDIA_DIR} (mode $(stat -c '%a' "$MEDIA_DIR"))"
  echo "Identifiants     : fichier privé ${CREDS_FILE} (chmod 0600, hors dépôt)"
  echo "                   Lire en local : cat \"${CREDS_FILE}\""
  echo "============================================================"
}

cmd_status() {
  require_local_docker_daemon
  if ! load_state; then
    echo "STATUT UAT : NON INITIALISÉ (répertoire d'état absent : $STATE_DIR)"
    exit 0
  fi

  local candidate_sha dirty_tag
  candidate_sha="$(current_git_sha)"
  dirty_tag="$(current_git_dirty_tag)"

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
  echo "Candidat Git     : ${candidate_sha} (${dirty_tag})"
  echo "Sources alignées : backend=${REPO_ROOT_REAL}/backend | frontend=${FRONTEND_DIR}"
  echo "Instance ID      : ${ERGON_UAT_INSTANCE_ID}"
  echo "Projet Compose   : ${ERGON_UAT_COMPOSE_PROJECT}"
  echo "Contexte Docker  : $(docker context show) ($(docker context inspect --format '{{.Endpoints.docker.Host}}'))"
  echo "Répertoire état  : ${ERGON_UAT_STATE_DIR} (mode $(stat -c '%a' "$STATE_DIR"))"
  echo "Peuplement init. : $( [ -f "$SEEDED_MARKER" ] && echo "EFFECTUÉ (dossiers préservés sur redémarrage)" || echo "EN ATTENTE" )"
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
    --filter "label=com.ergon.uat.repo_root=${ERGON_UAT_REPO_ROOT}" \
    --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
}

cmd_stop() {
  require_local_docker_daemon
  if ! load_state; then
    echo "Aucune instance UAT initialisée dans $STATE_DIR."
    exit 0
  fi
  echo "Arrêt non destructif de l'instance UAT ${ERGON_UAT_INSTANCE_ID}..."
  stop_managed_pid "$PIDS_DIR/frontend.pid" "vite --host 127.0.0.1 --port ${ERGON_UAT_FRONTEND_PORT}"
  stop_managed_pid "$PIDS_DIR/backend.pid" "manage.py runserver 127.0.0.1:${ERGON_UAT_BACKEND_PORT}"
  docker compose -p "$ERGON_UAT_COMPOSE_PROJECT" --env-file "$META_FILE" --env-file "$SECRETS_FILE" -f "$COMPOSE_FILE" stop
  echo "Arrêt terminé. Base PostgreSQL, dossiers testeurs, médias privés et configuration persistée conservés."
}

cmd_reset() {
  local confirm="${1:-}"
  if [ "$confirm" != "--confirm-uat-reset" ]; then
    echo "REFUSÉ : la réinitialisation exige l'option explicite --confirm-uat-reset." >&2
    exit 2
  fi
  require_local_docker_daemon
  if ! load_state; then
    echo "Aucune instance UAT gérée détectée dans $STATE_DIR (rien supprimé)."
    exit 0
  fi

  echo "Réinitialisation protégée de l'instance vérifiée ${ERGON_UAT_INSTANCE_ID}..."
  stop_managed_pid "$PIDS_DIR/frontend.pid" "vite --host 127.0.0.1 --port ${ERGON_UAT_FRONTEND_PORT}"
  stop_managed_pid "$PIDS_DIR/backend.pid" "manage.py runserver 127.0.0.1:${ERGON_UAT_BACKEND_PORT}"

  local id
  while IFS= read -r id; do
    [ -z "$id" ] && continue
    if verify_docker_resource_labels container "$id"; then
      docker rm -f "$id" >/dev/null
    fi
  done < <(docker ps -aq \
    --filter "label=com.ergon.uat.managed=true" \
    --filter "label=com.ergon.uat.instance=${ERGON_UAT_INSTANCE_ID}" \
    --filter "label=com.ergon.uat.state_dir=${ERGON_UAT_STATE_DIR}" \
    --filter "label=com.ergon.uat.repo_root=${ERGON_UAT_REPO_ROOT}")

  while IFS= read -r id; do
    [ -z "$id" ] && continue
    if verify_docker_resource_labels volume "$id"; then
      docker volume rm "$id" >/dev/null
    fi
  done < <(docker volume ls -q \
    --filter "label=com.ergon.uat.managed=true" \
    --filter "label=com.ergon.uat.instance=${ERGON_UAT_INSTANCE_ID}" \
    --filter "label=com.ergon.uat.state_dir=${ERGON_UAT_STATE_DIR}" \
    --filter "label=com.ergon.uat.repo_root=${ERGON_UAT_REPO_ROOT}")

  while IFS= read -r id; do
    [ -z "$id" ] && continue
    if verify_docker_resource_labels network "$id"; then
      docker network rm "$id" >/dev/null || true
    fi
  done < <(docker network ls -q \
    --filter "label=com.ergon.uat.managed=true" \
    --filter "label=com.ergon.uat.instance=${ERGON_UAT_INSTANCE_ID}" \
    --filter "label=com.ergon.uat.state_dir=${ERGON_UAT_STATE_DIR}" \
    --filter "label=com.ergon.uat.repo_root=${ERGON_UAT_REPO_ROOT}")

  rm -rf -- "$MEDIA_DIR" "$PIDS_DIR" "$LOGS_DIR" "$STATE_DIR/staticfiles" \
    "$META_FILE" "$SECRETS_FILE" "$MODE_FILE" "$SEEDED_MARKER" "$CREDS_FILE"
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
