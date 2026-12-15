#!/usr/bin/env bash
set -Eeuo pipefail

# Protected UAT backup, restore, and transition tool (old worktree -> main).
#
# Invariants:
# - NEVER modifies, stops, or resets the source UAT instance.
# - NEVER bypasses instance.meta ownership: target instance gets a fresh,
#   strictly validated instance.meta bound to the current checkout (main) with
#   a distinct instance ID, compose project, and non-colliding localhost ports.
# - NEVER regenerates or overwrites historical cryptographic keys or tenant ID:
#   preserves exact secrets.env (including TITANSIGN_SINGLE_TENANT_ID and
#   TITANSIGN_EVIDENCE_WRAPPING_KEY) and verifies SHA-256 integrity.
# - Verifies SHA256SUMS of the entire backup bundle before any restore mutation.
# - Validates tar members (no absolute paths, no '..', no symlinks/hardlinks)
#   before extracting private media.
# - Restores PostgreSQL dump atomically (--single-transaction --exit-on-error),
#   runs idempotent forward migrations + least-privilege runtime verification,
#   and verifies post-restore row counts & media digests against the manifest.

umask 077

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

COMPOSE_FILE="$SCRIPT_DIR/compose.uat.yaml"
SEED_SCRIPT="$SCRIPT_DIR/seed_uat.py"
STATE_MARKER="ergon-uat-managed-v1"
COMPOSE_PROJECT_PREFIX="ergon_uat_local"
UAT_DB_NAME="ergon_uat_erp"
UAT_ADMIN_USER="ergon_uat_migrator"
UAT_APP_USER="ergon_uat_app"

META_ALLOWED_KEYS="ERGON_UAT_STATE_MARKER|ERGON_UAT_INSTANCE_ID|ERGON_UAT_COMPOSE_PROJECT|ERGON_UAT_STATE_DIR|ERGON_UAT_REPO_ROOT|ERGON_UAT_PG_PORT|ERGON_UAT_REDIS_PORT|ERGON_UAT_BACKEND_PORT|ERGON_UAT_FRONTEND_PORT|ERGON_UAT_POSTGRES_DB|ERGON_UAT_POSTGRES_ADMIN_USER|ERGON_UAT_POSTGRES_APP_USER"
SECRETS_ALLOWED_KEYS="ERGON_UAT_DJANGO_SECRET_KEY|ERGON_UAT_POSTGRES_ADMIN_PASSWORD|ERGON_UAT_POSTGRES_APP_PASSWORD|ERGON_UAT_REDIS_PASSWORD|ERGON_UAT_TITANSIGN_TENANT_ID|ERGON_UAT_TITANSIGN_WRAPPING_KEY"
MODE_ALLOWED_KEYS="ERGON_UAT_MODE|TITANSIGN_ENABLED|TITANSIGN_EMPLOYEE_CAPTURE_ENABLED|TITANSIGN_PAPER_SCAN_ENABLED|TITANSIGN_OPERATIONAL_FREEZE_ENABLED"
MANIFEST_ALLOWED_KEYS="BACKUP_FORMAT|BACKUP_CREATED_AT|SOURCE_REPO_ROOT|SOURCE_GIT_SHA|SOURCE_INSTANCE_ID|SOURCE_STATE_DIR|SECRETS_SHA256|TENANT_ID_SHA256|WRAPPING_KEY_SHA256|COUNT_USERS|COUNT_RESERVATIONS|COUNT_EVENTS|COUNT_DOCUMENTS|COUNT_TITANSIGN_ROWS|COUNT_MEDIA_FILES"

print_usage() {
  cat <<'USAGE'
Usage:
  bash deploy/uat/transition-to-main.sh backup \
    --source-state-dir <path> --backup-dir <path>

  bash deploy/uat/transition-to-main.sh restore-to-target \
    --backup-dir <path> --target-state-dir <path>

  bash deploy/uat/transition-to-main.sh verify-backup \
    --backup-dir <path>

Description:
  Transition protégée d'une instance UAT existante (ex. liée à un worktree)
  vers une nouvelle instance UAT isolée issue du checkout courant (main),
  sans modifier ni réinitialiser l'instance source et sans régénérer les clés
  de chiffrement historiques.
USAGE
}

require_local_docker_daemon() {
  if [ -n "${DOCKER_HOST:-}" ]; then
    case "$DOCKER_HOST" in
      unix:///*|npipe:////./pipe/*) ;;
      *)
        echo "ERROR: DOCKER_HOST distant interdit pour la transition UAT ($DOCKER_HOST)." >&2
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
  for bin in docker openssl "$PYTHON_BIN" realpath stat sha256sum tar; do
    if ! command -v "$bin" >/dev/null 2>&1 && [ ! -x "$bin" ]; then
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

validate_safe_external_dir_path() {
  local raw_path="$1"
  local label="$2"
  if [ -z "$raw_path" ]; then
    echo "ERROR: $label ne peut pas être vide." >&2
    exit 2
  fi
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
    /|/tmp|/var|/var/tmp|/etc|/usr|/root|"$home_real")
      echo "ERROR: $label interdit (répertoire système ou HOME) : $resolved" >&2
      exit 2
      ;;
    /etc/*|/usr/*|/bin/*|/sbin/*|/lib/*|/proc/*|/sys/*|/dev/*)
      echo "ERROR: $label interdit dans un répertoire système : $resolved" >&2
      exit 2
      ;;
  esac
  case "$resolved" in
    "$REPO_ROOT_REAL"|"$REPO_ROOT_REAL"/*|"$COMMON_REPO_ROOT"|"$COMMON_REPO_ROOT"/*)
      echo "ERROR: $label ne doit jamais résider dans le dépôt Git : $resolved" >&2
      exit 2
      ;;
  esac
}

load_kv_file_safely() {
  local file_path="$1"
  local allowed_keys_regex="$2"
  local prefix="${3:-}"
  local current_uid file_uid file_mode line key val

  if [ ! -f "$file_path" ] || [ -L "$file_path" ]; then
    echo "ERROR: fichier absent ou invalide (lien symbolique interdit) : $file_path" >&2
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
    printf -v "${prefix}${key}" '%s' "$val"
  done <"$file_path"
}

find_free_port() {
  local start_port="$1"
  "$PYTHON_BIN" - "$start_port" <<'PY'
import socket, sys
port = int(sys.argv[1])
for candidate in range(port, port + 300):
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

find_verified_db_container() {
  local instance_id="$1"
  local state_dir_real="$2"
  local repo_root_expected="$3"
  local cid labels_out expected
  cid="$(docker ps -q \
    --filter "label=com.ergon.uat.managed=true" \
    --filter "label=com.ergon.uat.instance=${instance_id}" \
    --filter "label=com.ergon.uat.state_dir=${state_dir_real}" \
    --filter "label=com.ergon.uat.repo_root=${repo_root_expected}" \
    --filter "label=com.ergon.uat.role=postgres-uat" | head -n 1)"
  if [ -z "$cid" ]; then
    echo "ERROR: aucun conteneur PostgreSQL UAT actif trouvé pour l'instance ${instance_id} (${state_dir_real})." >&2
    echo "       Démarrez d'abord l'instance source (ou son service db) avant la sauvegarde." >&2
    exit 2
  fi
  labels_out="$(docker inspect --format '{{index .Config.Labels "com.ergon.uat.managed"}}|{{index .Config.Labels "com.ergon.uat.instance"}}|{{index .Config.Labels "com.ergon.uat.state_dir"}}|{{index .Config.Labels "com.ergon.uat.repo_root"}}|{{index .Config.Labels "com.ergon.uat.role"}}' "$cid")"
  expected="true|${instance_id}|${state_dir_real}|${repo_root_expected}|postgres-uat"
  if [ "$labels_out" != "$expected" ]; then
    echo "ERROR: labels Docker incohérents sur le conteneur DB ($labels_out != $expected)." >&2
    exit 2
  fi
  printf '%s\n' "$cid"
}

collect_db_counts() {
  local db_cid="$1"
  local db_user="$2"
  local db_pass="$3"
  local db_name="$4"
  local out
  out="$(docker exec -e PGPASSWORD="$db_pass" "$db_cid" \
    psql -U "$db_user" -d "$db_name" -At -F '=' -v ON_ERROR_STOP=1 -c "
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
  if [ -z "$out" ] || ! printf '%s\n' "$out" | grep -q '^COUNT_USERS='; then
    echo "ERROR: échec de la collecte des compteurs PostgreSQL (résultat vide ou incomplet)." >&2
    exit 1
  fi
  printf '%s\n' "$out"
}

cmd_backup() {
  local source_dir="$1"
  local backup_dir="$2"

  require_tools
  validate_safe_external_dir_path "$source_dir" "--source-state-dir"
  validate_safe_external_dir_path "$backup_dir" "--backup-dir"

  local source_real backup_real
  if [ ! -d "$source_dir" ] || [ -L "$source_dir" ]; then
    echo "ERROR: --source-state-dir introuvable ou invalide : $source_dir" >&2
    exit 2
  fi
  source_real="$(realpath -e "$source_dir")"
  backup_real="$(realpath -m "$backup_dir")"

  if [ "$source_real" = "$backup_real" ]; then
    echo "ERROR: --backup-dir ne peut pas être identique à --source-state-dir." >&2
    exit 2
  fi
  case "$backup_real" in
    "$source_real"/*)
      echo "ERROR: --backup-dir ne doit pas être à l'intérieur de --source-state-dir." >&2
      exit 2
      ;;
  esac

  local current_uid src_uid src_mode
  current_uid="$(id -u)"
  src_uid="$(stat -c '%u' "$source_real")"
  src_mode="$(stat -c '%a' "$source_real")"
  if [ "$src_uid" != "$current_uid" ] || [ "$src_mode" != "700" ]; then
    echo "ERROR: --source-state-dir doit appartenir à l'utilisateur courant en mode 700 (uid=$src_uid mode=$src_mode)." >&2
    exit 2
  fi

  if [ -e "$backup_dir" ] || [ -L "$backup_dir" ]; then
    if [ -L "$backup_dir" ] || [ ! -d "$backup_dir" ]; then
      echo "ERROR: --backup-dir existe mais n'est pas un répertoire standard : $backup_dir" >&2
      exit 2
    fi
    if [ -n "$(ls -A "$backup_dir" 2>/dev/null)" ]; then
      echo "ERROR: --backup-dir existe déjà et n'est pas vide : $backup_dir (refus d'écrasement)." >&2
      exit 2
    fi
  fi

  load_kv_file_safely "$source_real/instance.meta" "$META_ALLOWED_KEYS" "SRC_"
  load_kv_file_safely "$source_real/secrets.env" "$SECRETS_ALLOWED_KEYS" "SRC_"
  load_kv_file_safely "$source_real/mode.env" "$MODE_ALLOWED_KEYS" "SRC_"

  if [ "${SRC_ERGON_UAT_STATE_MARKER:-}" != "$STATE_MARKER" ]; then
    echo "ERROR: marqueur instance.meta source invalide." >&2
    exit 2
  fi
  if [ "${SRC_ERGON_UAT_STATE_DIR:-}" != "$source_real" ]; then
    echo "ERROR: ERGON_UAT_STATE_DIR incohérent dans l'instance source." >&2
    exit 2
  fi

  local db_cid
  db_cid="$(find_verified_db_container "$SRC_ERGON_UAT_INSTANCE_ID" "$source_real" "$SRC_ERGON_UAT_REPO_ROOT")"

  mkdir -m 700 -p "$backup_real/state"
  chmod 700 "$backup_real" "$backup_real/state"

  echo "[1/5] Sauvegarde PostgreSQL UAT (source=${SRC_ERGON_UAT_INSTANCE_ID}, sans modification de la source)..."
  docker exec -e PGPASSWORD="$SRC_ERGON_UAT_POSTGRES_ADMIN_PASSWORD" "$db_cid" \
    pg_dump -U "$SRC_ERGON_UAT_POSTGRES_ADMIN_USER" \
            -d "$SRC_ERGON_UAT_POSTGRES_DB" \
            -Fc -Z6 --no-owner --no-acl \
    >"$backup_real/database.dump"
  chmod 600 "$backup_real/database.dump"
  if [ ! -s "$backup_real/database.dump" ]; then
    echo "ERROR: database.dump vide après pg_dump." >&2
    exit 1
  fi

  echo "[2/5] Sauvegarde des médias privés et empreintes individuelles..."
  if [ ! -d "$source_real/media" ] || [ -L "$source_real/media" ]; then
    echo "ERROR: répertoire media source introuvable ou lien symbolique : $source_real/media" >&2
    exit 2
  fi
  (
    cd "$source_real/media"
    find . -type f | LC_ALL=C sort | while IFS= read -r rel; do
      sha256sum -- "$rel"
    done
  ) >"$backup_real/media.sha256"
  chmod 600 "$backup_real/media.sha256"
  local media_count
  media_count="$(wc -l <"$backup_real/media.sha256" | tr -d ' ')"
  tar -C "$source_real/media" -czf "$backup_real/media.tar.gz" .
  chmod 600 "$backup_real/media.tar.gz"

  echo "[3/5] Sauvegarde protégée des paramètres, références tenant et clés historiques..."
  for fname in instance.meta secrets.env mode.env; do
    cp -p "$source_real/$fname" "$backup_real/state/$fname"
    chmod 600 "$backup_real/state/$fname"
  done
  for optfile in credentials.txt seeded.marker; do
    if [ -f "$source_real/$optfile" ] && [ ! -L "$source_real/$optfile" ]; then
      cp -p "$source_real/$optfile" "$backup_real/state/$optfile"
      chmod 600 "$backup_real/state/$optfile"
    fi
  done

  echo "[4/5] Collecte des compteurs de référence et écriture de MANIFEST.env..."
  local source_git_sha="unknown"
  if [ -d "$SRC_ERGON_UAT_REPO_ROOT" ] && git -C "$SRC_ERGON_UAT_REPO_ROOT" rev-parse HEAD >/dev/null 2>&1; then
    source_git_sha="$(git -C "$SRC_ERGON_UAT_REPO_ROOT" rev-parse HEAD)"
  fi
  local secrets_sha tenant_sha wrap_sha db_counts
  secrets_sha="$(sha256sum "$backup_real/state/secrets.env" | awk '{print $1}')"
  tenant_sha="$(printf '%s' "$SRC_ERGON_UAT_TITANSIGN_TENANT_ID" | sha256sum | awk '{print $1}')"
  wrap_sha="$(printf '%s' "$SRC_ERGON_UAT_TITANSIGN_WRAPPING_KEY" | sha256sum | awk '{print $1}')"
  db_counts="$(collect_db_counts "$db_cid" "$SRC_ERGON_UAT_POSTGRES_ADMIN_USER" "$SRC_ERGON_UAT_POSTGRES_ADMIN_PASSWORD" "$SRC_ERGON_UAT_POSTGRES_DB")"

  cat >"$backup_real/MANIFEST.env" <<EOF
BACKUP_FORMAT=ergon-uat-transition-v1
BACKUP_CREATED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
SOURCE_REPO_ROOT=$SRC_ERGON_UAT_REPO_ROOT
SOURCE_GIT_SHA=$source_git_sha
SOURCE_INSTANCE_ID=$SRC_ERGON_UAT_INSTANCE_ID
SOURCE_STATE_DIR=$source_real
SECRETS_SHA256=$secrets_sha
TENANT_ID_SHA256=$tenant_sha
WRAPPING_KEY_SHA256=$wrap_sha
COUNT_MEDIA_FILES=$media_count
$db_counts
EOF
  chmod 600 "$backup_real/MANIFEST.env"

  echo "[5/5] Génération et vérification SHA256SUMS..."
  (
    cd "$backup_real"
    find . -type f ! -name 'SHA256SUMS' | LC_ALL=C sort | while IFS= read -r rel; do
      sha256sum -- "$rel"
    done >SHA256SUMS
    chmod 600 SHA256SUMS
    sha256sum -c SHA256SUMS
  )

  echo ""
  echo "============================================================"
  echo "SAUVEGARDE UAT VÉRIFIÉE (SOURCE INTACTE)"
  echo "============================================================"
  echo "Source instance  : $SRC_ERGON_UAT_INSTANCE_ID ($source_real)"
  echo "Source SHA       : $source_git_sha"
  echo "Dossier backup   : $backup_real (mode $(stat -c '%a' "$backup_real"))"
  echo "Compteurs DB     : $(printf '%s' "$db_counts" | tr '\n' ' ')"
  echo "Fichiers médias  : $media_count"
  echo "Clés préservées  : secrets_sha256=${secrets_sha:0:16}... wrapping_key_sha256=${wrap_sha:0:16}..."
  echo "============================================================"
}

verify_backup_dir_integrity() {
  local backup_dir="$1"
  validate_safe_external_dir_path "$backup_dir" "--backup-dir"
  if [ ! -d "$backup_dir" ] || [ -L "$backup_dir" ]; then
    echo "ERROR: --backup-dir introuvable ou invalide : $backup_dir" >&2
    exit 2
  fi
  local backup_real current_uid b_uid b_mode
  backup_real="$(realpath -e "$backup_dir")"
  current_uid="$(id -u)"
  b_uid="$(stat -c '%u' "$backup_real")"
  b_mode="$(stat -c '%a' "$backup_real")"
  if [ "$b_uid" != "$current_uid" ] || [ "$b_mode" != "700" ]; then
    echo "ERROR: --backup-dir doit appartenir à l'utilisateur courant en mode 700 (uid=$b_uid mode=$b_mode)." >&2
    exit 2
  fi
  if [ ! -f "$backup_real/SHA256SUMS" ] || [ -L "$backup_real/SHA256SUMS" ]; then
    echo "ERROR: SHA256SUMS absent dans $backup_real." >&2
    exit 2
  fi
  (
    cd "$backup_real"
    sha256sum -c SHA256SUMS >/dev/null
  )
  # Ensure required artifacts are all explicitly covered by SHA256SUMS
  for req in "./database.dump" "./media.tar.gz" "./media.sha256" "./MANIFEST.env" "./state/instance.meta" "./state/secrets.env" "./state/mode.env"; do
    if ! grep -Fq "  $req" "$backup_real/SHA256SUMS"; then
      echo "ERROR: artefact obligatoire non couvert par SHA256SUMS : $req" >&2
      exit 2
    fi
  done
}

validate_and_extract_media_tar() {
  local tar_path="$1"
  local dest_dir="$2"
  "$PYTHON_BIN" - "$tar_path" "$dest_dir" <<'PY'
import os
import sys
import tarfile
from pathlib import Path

tar_path = Path(sys.argv[1])
dest_dir = Path(sys.argv[2]).resolve()

with tarfile.open(tar_path, "r:gz") as tf:
    members = tf.getmembers()
    for m in members:
        name = m.name
        if name in (".", "./"):
            continue
        if name.startswith("/") or ".." in Path(name).parts:
            raise SystemExit(f"ERROR: chemin dangereux dans media.tar.gz : {name!r}")
        if m.issym() or m.islnk() or m.ischr() or m.isblk() or m.isfifo():
            raise SystemExit(f"ERROR: entrée spéciale/lien interdite dans media.tar.gz : {name!r}")
        target = (dest_dir / name).resolve()
        if target != dest_dir and dest_dir not in target.parents:
            raise SystemExit(f"ERROR: évasion de répertoire détectée : {name!r}")
    for m in members:
        if m.name in (".", "./"):
            continue
        if m.isdir():
            (dest_dir / m.name).mkdir(parents=True, exist_ok=True)
            os.chmod(dest_dir / m.name, 0o700)
        elif m.isfile():
            out_path = dest_dir / m.name
            out_path.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(m)
            assert src is not None
            with open(out_path, "wb") as f:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
            os.chmod(out_path, 0o600)
PY
}

cmd_verify_backup() {
  local backup_dir="$1"
  require_tools
  verify_backup_dir_integrity "$backup_dir"
  local backup_real
  backup_real="$(realpath -e "$backup_dir")"
  load_kv_file_safely "$backup_real/MANIFEST.env" "$MANIFEST_ALLOWED_KEYS" "MAN_"
  echo "OK: sauvegarde vérifiée ($backup_real) — format=${MAN_BACKUP_FORMAT}, source_sha=${MAN_SOURCE_GIT_SHA}, users=${MAN_COUNT_USERS}, reservations=${MAN_COUNT_RESERVATIONS}, events=${MAN_COUNT_EVENTS}, documents=${MAN_COUNT_DOCUMENTS}, titansign_rows=${MAN_COUNT_TITANSIGN_ROWS}, media=${MAN_COUNT_MEDIA_FILES}."
}

cmd_restore_to_target() {
  local backup_dir="$1"
  local target_dir="$2"

  require_tools
  echo "[1/7] Vérification d'intégrité cryptographique SHA256SUMS de la sauvegarde..."
  verify_backup_dir_integrity "$backup_dir"
  local backup_real
  backup_real="$(realpath -e "$backup_dir")"

  load_kv_file_safely "$backup_real/MANIFEST.env" "$MANIFEST_ALLOWED_KEYS" "MAN_"
  load_kv_file_safely "$backup_real/state/instance.meta" "$META_ALLOWED_KEYS" "BK_META_"
  load_kv_file_safely "$backup_real/state/secrets.env" "$SECRETS_ALLOWED_KEYS" "BK_SEC_"
  load_kv_file_safely "$backup_real/state/mode.env" "$MODE_ALLOWED_KEYS" "BK_MODE_"

  validate_safe_external_dir_path "$target_dir" "--target-state-dir"
  local target_real
  target_real="$(realpath -m "$target_dir")"
  if [ "$target_real" = "$MAN_SOURCE_STATE_DIR" ]; then
    echo "ERROR: --target-state-dir ne doit pas écraser l'instance source ($MAN_SOURCE_STATE_DIR)." >&2
    exit 2
  fi
  if [ "$target_real" = "$backup_real" ]; then
    echo "ERROR: --target-state-dir ne peut pas être identique à --backup-dir." >&2
    exit 2
  fi
  if [ -e "$target_dir" ] || [ -L "$target_dir" ]; then
    if [ -L "$target_dir" ] || [ ! -d "$target_dir" ]; then
      echo "ERROR: --target-state-dir existe et n'est pas un répertoire standard : $target_dir" >&2
      exit 2
    fi
    if [ -n "$(ls -A "$target_dir" 2>/dev/null)" ]; then
      echo "ERROR: --target-state-dir existe déjà et n'est pas vide : $target_dir (refus d'écrasement)." >&2
      exit 2
    fi
  fi

  echo "[2/7] Création de la nouvelle instance UAT liée au checkout courant (${REPO_ROOT_REAL})..."
  mkdir -m 700 -p "$target_real/media" "$target_real/pids" "$target_real/logs"
  chmod 700 "$target_real" "$target_real/media" "$target_real/pids" "$target_real/logs"

  local new_instance_id new_project pg_port redis_port backend_port frontend_port
  new_instance_id="uat-$(openssl rand -hex 6)"
  new_project="${COMPOSE_PROJECT_PREFIX}_${new_instance_id//-/_}"
  pg_port="$(find_free_port "${ERGON_UAT_PG_PORT:-15442}")"
  redis_port="$(find_free_port "${ERGON_UAT_REDIS_PORT:-16389}")"
  backend_port="$(find_free_port "${ERGON_UAT_BACKEND_PORT:-18010}")"
  frontend_port="$(find_free_port "${ERGON_UAT_FRONTEND_PORT:-15883}")"

  cat >"$target_real/instance.meta" <<EOF
ERGON_UAT_STATE_MARKER=$STATE_MARKER
ERGON_UAT_INSTANCE_ID=$new_instance_id
ERGON_UAT_COMPOSE_PROJECT=$new_project
ERGON_UAT_STATE_DIR=$target_real
ERGON_UAT_REPO_ROOT=$REPO_ROOT_REAL
ERGON_UAT_PG_PORT=$pg_port
ERGON_UAT_REDIS_PORT=$redis_port
ERGON_UAT_BACKEND_PORT=$backend_port
ERGON_UAT_FRONTEND_PORT=$frontend_port
ERGON_UAT_POSTGRES_DB=$UAT_DB_NAME
ERGON_UAT_POSTGRES_ADMIN_USER=$UAT_ADMIN_USER
ERGON_UAT_POSTGRES_APP_USER=$UAT_APP_USER
EOF
  chmod 600 "$target_real/instance.meta"

  echo "[3/7] Restauration EXACTE des clés historiques, tenant et marqueurs (zéro régénération de clé)..."
  cp -p "$backup_real/state/secrets.env" "$target_real/secrets.env"
  cp -p "$backup_real/state/mode.env" "$target_real/mode.env"
  chmod 600 "$target_real/secrets.env" "$target_real/mode.env"
  for optfile in credentials.txt seeded.marker; do
    if [ -e "$backup_real/state/$optfile" ] || [ -L "$backup_real/state/$optfile" ]; then
      if [ -L "$backup_real/state/$optfile" ] || [ ! -f "$backup_real/state/$optfile" ]; then
        echo "ERROR: fichier optionnel invalide ou lien symbolique dans la sauvegarde : state/$optfile" >&2
        exit 2
      fi
      if ! grep -Fq "  ./state/$optfile" "$backup_real/SHA256SUMS"; then
        echo "ERROR: fichier optionnel state/$optfile non couvert par SHA256SUMS." >&2
        exit 2
      fi
      cp -p "$backup_real/state/$optfile" "$target_real/$optfile"
      chmod 600 "$target_real/$optfile"
    fi
  done

  local restored_secrets_sha
  restored_secrets_sha="$(sha256sum "$target_real/secrets.env" | awk '{print $1}')"
  if [ "$restored_secrets_sha" != "$MAN_SECRETS_SHA256" ]; then
    echo "ERROR: empreinte secrets.env divergente après copie ($restored_secrets_sha != $MAN_SECRETS_SHA256)." >&2
    exit 1
  fi

  echo "[4/7] Extraction sécurisée et contrôle SHA-256 des médias privés..."
  validate_and_extract_media_tar "$backup_real/media.tar.gz" "$target_real/media"
  if [ -s "$backup_real/media.sha256" ]; then
    (
      cd "$target_real/media"
      sha256sum -c "$backup_real/media.sha256" >/dev/null
    )
  fi

  echo "[5/7] Démarrage PostgreSQL 17.10 & Redis 7.4.9 dédiés à la nouvelle instance (${new_project})..."
  docker compose -p "$new_project" \
    --env-file "$target_real/instance.meta" \
    --env-file "$target_real/secrets.env" \
    -f "$COMPOSE_FILE" up -d --wait

  local target_db_cid
  target_db_cid="$(find_verified_db_container "$new_instance_id" "$target_real" "$REPO_ROOT_REAL")"

  echo "[6/7] Restauration atomique du dump PostgreSQL + migrations idempotentes de main..."
  local tmp_dump_in_container="/tmp/ergon_restore_${new_instance_id}.dump"
  docker cp "$backup_real/database.dump" "${target_db_cid}:${tmp_dump_in_container}"
  docker exec -e PGPASSWORD="$BK_SEC_ERGON_UAT_POSTGRES_ADMIN_PASSWORD" "$target_db_cid" \
    sh -c 'trap "rm -f \"$1\"" EXIT; chmod 600 "$1" && pg_restore -U "$2" -d "$3" --no-owner --no-privileges --single-transaction --exit-on-error "$1"' \
    -- "$tmp_dump_in_container" "$UAT_ADMIN_USER" "$UAT_DB_NAME"

  (
    export ERGON_UAT_ISOLATED="1"
    export DJANGO_SETTINGS_MODULE="config.settings"
    export DJANGO_DEBUG="false"
    export DJANGO_SECRET_KEY="$BK_SEC_ERGON_UAT_DJANGO_SECRET_KEY"
    export DJANGO_ALLOWED_HOSTS="127.0.0.1,localhost"
    export POSTGRES_DB="$UAT_DB_NAME"
    export POSTGRES_HOST="127.0.0.1"
    export POSTGRES_PORT="$pg_port"
    export POSTGRES_USER="$UAT_ADMIN_USER"
    export POSTGRES_PASSWORD="$BK_SEC_ERGON_UAT_POSTGRES_ADMIN_PASSWORD"
    export ERGON_UAT_POSTGRES_APP_USER="$UAT_APP_USER"
    export ERGON_UAT_POSTGRES_APP_PASSWORD="$BK_SEC_ERGON_UAT_POSTGRES_APP_PASSWORD"
    export REDIS_HOST="127.0.0.1"
    export REDIS_PORT="$redis_port"
    export REDIS_PASSWORD="$BK_SEC_ERGON_UAT_REDIS_PASSWORD"
    export DJANGO_MEDIA_ROOT="$target_real/media"
    export DJANGO_STATIC_ROOT="$target_real/staticfiles"
    export TITANSIGN_SCHEMA="titansign"
    export TITANSIGN_SINGLE_TENANT_ID="$BK_SEC_ERGON_UAT_TITANSIGN_TENANT_ID"
    export TITANSIGN_EVIDENCE_WRAPPING_KEY="$BK_SEC_ERGON_UAT_TITANSIGN_WRAPPING_KEY"
    export EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"

    "$PYTHON_BIN" "$SEED_SCRIPT" --mode migrate

    export POSTGRES_USER="$UAT_APP_USER"
    export POSTGRES_PASSWORD="$BK_SEC_ERGON_UAT_POSTGRES_APP_PASSWORD"
    "$PYTHON_BIN" "$SEED_SCRIPT" --mode verify-runtime
  )

  echo "[7/7] Vérification des compteurs restaurés vs MANIFEST.env..."
  local restored_counts
  restored_counts="$(collect_db_counts "$target_db_cid" "$UAT_ADMIN_USER" "$BK_SEC_ERGON_UAT_POSTGRES_ADMIN_PASSWORD" "$UAT_DB_NAME")"
  "$PYTHON_BIN" - "$backup_real/MANIFEST.env" "$restored_counts" <<'PY'
import sys

expected = {}
with open(sys.argv[1], "r", encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.startswith("COUNT_"):
            expected[k] = int(v)

actual = {}
for line in sys.argv[2].splitlines():
    line = line.strip()
    if "=" in line:
        k, v = line.split("=", 1)
        actual[k] = int(v)

for key in ("COUNT_USERS", "COUNT_RESERVATIONS", "COUNT_EVENTS", "COUNT_DOCUMENTS", "COUNT_TITANSIGN_ROWS"):
    exp = expected.get(key, 0)
    act = actual.get(key, -1)
    if act < exp:
        raise SystemExit(f"ERROR: perte de données détectée sur {key}: restauré={act} < attendu={exp}")
    print(f"  OK {key}: source={exp} -> restauré={act}")
PY

  local target_sha
  target_sha="$(git -C "$REPO_ROOT_REAL" rev-parse HEAD 2>/dev/null || echo unknown)"
  echo ""
  echo "============================================================"
  echo "TRANSITION VERS MAIN RESTAURÉE ET VÉRIFIÉE"
  echo "============================================================"
  echo "Instance source  : INTACTE ($MAN_SOURCE_INSTANCE_ID @ $MAN_SOURCE_STATE_DIR)"
  echo "Nouvelle instance: $new_instance_id ($target_real)"
  echo "Checkout cible   : $REPO_ROOT_REAL (SHA=${target_sha})"
  echo "Ports alloués    : PG=${pg_port} Redis=${redis_port} Backend=${backend_port} Frontend=${frontend_port}"
  echo "Clés historiques : PRÉSERVÉES (secrets_sha256=${restored_secrets_sha:0:16}...)"
  echo "Médias privés    : ${MAN_COUNT_MEDIA_FILES} fichiers vérifiés par SHA-256"
  echo ""
  echo "Démarrer la nouvelle instance (mode OFF puis ON) :"
  echo "  ERGON_UAT_STATE_DIR=\"$target_real\" bash deploy/uat/ergon-uat.sh start-off"
  echo "  ERGON_UAT_STATE_DIR=\"$target_real\" bash deploy/uat/ergon-uat.sh start-on"
  echo ""
  echo "Rappel : conservez l'ancienne instance jusqu'à confirmation complète de la nouvelle."
  echo "============================================================"
}

SUBCMD="${1:-help}"
shift || true

SOURCE_DIR=""
BACKUP_DIR=""
TARGET_DIR=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --source-state-dir)
      [ "$#" -ge 2 ] || { echo "ERROR: --source-state-dir requiert une valeur." >&2; exit 2; }
      SOURCE_DIR="$2"
      shift 2
      ;;
    --backup-dir)
      [ "$#" -ge 2 ] || { echo "ERROR: --backup-dir requiert une valeur." >&2; exit 2; }
      BACKUP_DIR="$2"
      shift 2
      ;;
    --target-state-dir)
      [ "$#" -ge 2 ] || { echo "ERROR: --target-state-dir requiert une valeur." >&2; exit 2; }
      TARGET_DIR="$2"
      shift 2
      ;;
    -h|--help)
      print_usage
      exit 0
      ;;
    *)
      echo "ERROR: option inconnue '$1'" >&2
      print_usage
      exit 2
      ;;
  esac
done

case "$SUBCMD" in
  backup)
    cmd_backup "$SOURCE_DIR" "$BACKUP_DIR"
    ;;
  verify-backup)
    cmd_verify_backup "$BACKUP_DIR"
    ;;
  restore-to-target)
    cmd_restore_to_target "$BACKUP_DIR" "$TARGET_DIR"
    ;;
  help|--help|-h)
    print_usage
    ;;
  *)
    echo "ERROR: sous-commande inconnue '$SUBCMD'" >&2
    print_usage
    exit 2
    ;;
esac
