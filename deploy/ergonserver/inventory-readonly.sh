#!/usr/bin/env bash
set -Eeuo pipefail

# Inventaire strictement LECTURE SEULE et NON DESTRUCTIF pour l'hôte ErgonServer.
# Ne lit aucun secret (.env, clés privées, certificats privés, mots de passe).
# Ne modifie aucun fichier, service, conteneur ni base de données.

echo "============================================================"
echo "INVENTAIRE LECTURE SEULE ERGONSERVER — $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "============================================================"

echo ""
echo "## 1. Système d'exploitation et matériel"
uname -a
if [ -r /etc/os-release ]; then
  grep -E '^(PRETTY_NAME|ID|VERSION_ID)=' /etc/os-release || true
fi
echo "CPU cores : $(nproc 2>/dev/null || echo unknown)"
free -h 2>/dev/null || true
lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT 2>/dev/null || true

echo ""
echo "## 2. Volumes et espace disque"
df -hT --exclude-type=tmpfs --exclude-type=devtmpfs 2>/dev/null || df -h

echo ""
echo "## 3. Docker et Docker Compose"
if command -v docker >/dev/null 2>&1; then
  docker --version
  docker compose version 2>/dev/null || echo "docker compose v2 absent"
  docker info --format 'Docker Root Dir: {{.DockerRootDir}} | Storage Driver: {{.Driver}} | Running: {{.ContainersRunning}}' 2>/dev/null || true
  docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}' 2>/dev/null || true
  docker volume ls --format 'table {{.Name}}\t{{.Driver}}' 2>/dev/null || true
else
  echo "Docker non installé ou non accessible à cet utilisateur."
fi

echo ""
echo "## 4. PostgreSQL, Redis et Caddy (versions / présence binaire ou service)"
for tool in psql pg_basebackup pg_dump redis-cli caddy; do
  if command -v "$tool" >/dev/null 2>&1; then
    printf "%-16s : %s\n" "$tool" "$("$tool" --version 2>&1 | head -n 1)"
  else
    printf "%-16s : absent en natif (peut tourner dans Docker)\n" "$tool"
  fi
done
if command -v systemctl >/dev/null 2>&1; then
  systemctl list-units --type=service --state=running 2>/dev/null | grep -iE 'docker|postgres|redis|caddy|nginx|cron|backup|prometheus|node_exporter' || echo "Aucun service systemd correspondant détecté."
fi

echo ""
echo "## 5. Réseau et ports en écoute (sans valeurs privées)"
if command -v ss >/dev/null 2>&1; then
  ss -tulpn 2>/dev/null | head -n 40 || true
fi
if command -v ufw >/dev/null 2>&1; then
  ufw status 2>/dev/null || echo "ufw nécessite privilèges ou inactif"
fi

echo ""
echo "## 6. Destinations de sauvegarde, points de montage et supervision"
findmnt -t ext4,xfs,zfs,btrfs,nfs,nfs4,cifs,fuse.sshfs 2>/dev/null || mount | grep -E 'ext4|xfs|zfs|btrfs|nfs|cifs|backup' || true
for d in /backups /var/backups /mnt /srv /etc/ergon-erp; do
  if [ -d "$d" ]; then
    echo "Répertoire détecté : $d (permissions $(stat -c '%a %U:%G' "$d"))"
  fi
done
echo "Tâches cron système (/etc/cron.d) :"
ls -la /etc/cron.d 2>/dev/null || true

echo ""
echo "============================================================"
echo "FIN INVENTAIRE LECTURE SEULE (aucune modification effectuée)"
echo "============================================================"
