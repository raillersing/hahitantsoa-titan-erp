# Runbook — Recette Collective Privée ERP Ergon & Transition UAT vers `main`

> **Statut d'exécution sur ErgonServer : PRÉPARÉ / NON DÉPLOYÉ.**
> L'hôte ErgonServer n'est pas accessible en SSH depuis l'environnement WSL2 de développement.
> Aucune mutation de l'instance de production ErgonServer n'a été effectuée et aucune URL publique ou active n'est revendiquée tant que l'inventaire lecture seule (`deploy/ergonserver/inventory-readonly.sh`) et l'autorisation explicite de déploiement n'ont pas été réalisés par le propriétaire.

---

## 1. Architecture cible de la recette collective privée (Hors production)

La pile `deploy/collective-uat/` isole intégralement la recette collective de la production ErgonServer :

| Composant | Recette collective (`deploy/collective-uat/`) | Séparation vis-à-vis de la production |
|---|---|---|
| Projet Docker Compose | `ergon_collective_uat` | Distinct de `hahitantsoa_titan_erp_production` et `ergon_uat_local` |
| Base de données | PostgreSQL 17.10 (`ergon_collective_uat`, `synchronous_commit=on`) | Volume dédié `collective_postgres_data`, réseau `collective_internal` (non exposé) |
| Rôles PostgreSQL | `ergon_collective_migrator` (migrations) / `ergon_collective_app` (`NOSUPERUSER`, runtime) | Privilèges minimaux sur `public` et `titansign` |
| Cache / verrous | Redis 7.4.9 (`--appendonly yes --requirepass`) | Volume dédié `collective_redis_data`, réseau interne uniquement |
| Backend applicatif | **Gunicorn** (4 workers, utilisateur non-root `ergon` UID 10001, `DJANGO_DEBUG=false`) | **Jamais** `manage.py runserver` |
| Frontend & terminaison HTTPS (`edge`) | **SPA statique compilée (`npm run build`) servie directement par Caddy 2** (`Caddyfile.collective`, `tls internal`, HSTS, contrôle CIDR LAN/VPN, `/media/` bloqué en `403`) | **Jamais** de serveur de développement Vite ; écoute dédiée `${COLLECTIVE_BIND_IP}:${COLLECTIVE_HTTPS_PORT}` (défaut `127.0.0.1:8443`, aucune collision `80`/`443`) |
| Stockage privé | Volume dédié `collective_media_data` (`chmod 0700`) | Séparé des médias de production |
| Configuration & secrets | Dossier privé hors Git (`chmod 0700` / `0600`), généré par `init-config` | Aucun secret dans Git, aucune réutilisation des secrets de production |
| Journaux & supervision | Driver Docker `json-file` (`10m` × 5 rotations), logs JSON Caddy, `/healthz/`, `/readyz/` | Isolation et rotation bornée |
| Drapeaux TitanSign | `TITANSIGN_ENABLED=false` par défaut dans le code et au déploiement initial | Activation interne uniquement (`enable-titansign-internal`) ; Wacom physique, fournisseurs externes, biométrie et SaaS verrouillés `false` ; réseau `collective_internal` (`internal: true`, aucune sortie SMTP/Internet) |

### Convention d'URL privée prévue (NON DÉPLOYÉE à ce jour)

- **URL prévue (réseau local sécurisé ou VPN privé Ergon uniquement)** : `https://recette.ergon.lan:8443` (ou FQDN interne équivalent validé par le propriétaire dans `COLLECTIVE_FQDN`).
- **Accès réseau** : la barrière réseau principale doit être assurée par le pare-feu hôte (`ufw`/`nftables`) et l'écoute sur une IP LAN/VPN privée dédiée (`COLLECTIVE_BIND_IP`, `0.0.0.0` et `::` refusés par le script) ; le contrôle `COLLECTIVE_ALLOWED_CIDRS` dans Caddy apporte une défense en profondeur applicative (en conservant la plage bridge Docker locale si des sondes locales `127.0.0.1` sont exécutées). Jamais exposé publiquement sur Internet.

---

## 2. Transition protégée de l'instance UAT locale existante vers `main` (LOT C)

L'instance UAT locale actuellement active sur `127.0.0.1:15173` reste liée à son worktree d'origine (`erp-uat-launcher-and-inventory`) et **ne doit ni être réinitialisée ni être contournée**.

Pour migrer vers une nouvelle instance locale issue exclusivement de `main` tout en préservant les dossiers, comptes, médias privés et clés cryptographiques historiques :

```bash
# 1. Depuis le checkout propre de main, sauvegarder l'instance source SANS la stopper ni la modifier :
cd /home/raillersing/projects/hahitantsoa-titan-erp
bash deploy/uat/transition-to-main.sh backup \
  --source-state-dir "$HOME/.local/state/ergon-uat" \
  --backup-dir "$HOME/.local/state/ergon-uat-backups/transition-$(date -u +%Y%m%dT%H%M%SZ)"

# 2. Vérifier l'intégrité SHA256SUMS de la sauvegarde :
bash deploy/uat/transition-to-main.sh verify-backup \
  --backup-dir "$HOME/.local/state/ergon-uat-backups/transition-<TIMESTAMP>"

# 3. Restaurer vers une NOUVELLE instance dédiée à main (ports distincts, mêmes clés historiques) :
bash deploy/uat/transition-to-main.sh restore-to-target \
  --backup-dir "$HOME/.local/state/ergon-uat-backups/transition-<TIMESTAMP>" \
  --target-state-dir "$HOME/.local/state/ergon-uat-main"

# 4. Démarrer la nouvelle instance issue de main (vérification OFF puis activation interne ON) :
ERGON_UAT_STATE_DIR="$HOME/.local/state/ergon-uat-main" bash deploy/uat/ergon-uat.sh start-off
ERGON_UAT_STATE_DIR="$HOME/.local/state/ergon-uat-main" bash deploy/uat/ergon-uat.sh status
ERGON_UAT_STATE_DIR="$HOME/.local/state/ergon-uat-main" bash deploy/uat/ergon-uat.sh start-on
```

Garanties appliquées par `deploy/uat/transition-to-main.sh` :
- L'ancienne instance (`~/.local/state/ergon-uat`) reste intacte et disponible jusqu'à validation humaine complète de la nouvelle.
- `instance.meta` n'est jamais contourné : la nouvelle instance reçoit son propre `ERGON_UAT_INSTANCE_ID`, son propre `ERGON_UAT_COMPOSE_PROJECT` et un `ERGON_UAT_REPO_ROOT` pointant vers `main`.
- `secrets.env` (dont `ERGON_UAT_TITANSIGN_TENANT_ID` et `ERGON_UAT_TITANSIGN_WRAPPING_KEY`) est recopié à l'identique et contrôlé par SHA-256 : aucune clé historique n'est régénérée, assurant le déchiffrement intact des preuves TitanSign.
- Les compteurs DB (`users`, `reservations`, `events`, `documents`, tables `titansign.*`) et les empreintes individuelles de chaque média privé sont vérifiés après restauration.

---

## 3. Procédure de déploiement sur ErgonServer (après inventaire et autorisation)

Prérequis obligatoires sur ErgonServer :
1. Exécuter l'inventaire lecture seule : `bash deploy/ergonserver/inventory-readonly.sh`.
2. Vérifier que les ports de production (`80`/`443` ou ports existants) et la base de production sont distincts.
3. Cloner ou mettre à jour le dépôt sur le SHA qualifié de `main` dans un répertoire dédié à la recette (ex. `/opt/ergon-collective-uat-src`).

```bash
cd /opt/ergon-collective-uat-src
git fetch origin main
git checkout main
git pull --ff-only origin main

# 1. Initialiser la configuration privée hors dépôt (chmod 0700 / 0600, TitanSign=OFF) :
export ERGON_COLLECTIVE_CONFIG_DIR=/etc/ergon-collective-uat
export COLLECTIVE_FQDN=recette.ergon.lan
export COLLECTIVE_BIND_IP=<IP_LAN_OU_VPN_ERGONSERVER>
export COLLECTIVE_HTTPS_PORT=8443
export COLLECTIVE_ALLOWED_CIDRS="127.0.0.1/32 192.168.1.0/24 10.8.0.0/24"
bash deploy/collective-uat/ergon-collective.sh init-config

# 2. Déploiement initial et vérification TitanSign OFF :
bash deploy/collective-uat/ergon-collective.sh deploy-off
bash deploy/collective-uat/ergon-collective.sh status

# 3. Créer des comptes individuels pour chaque employé testeur (rôles: direction, commercial, comptable, logistique, sans_role) :
bash deploy/collective-uat/ergon-collective.sh add-tester \
  --username "prenom.nom" --first-name "Prénom" --last-name "Nom" --role commercial

# 4. Après vérification initiale OFF, activer TitanSign interne uniquement dans la recette :
bash deploy/collective-uat/ergon-collective.sh enable-titansign-internal
bash deploy/collective-uat/ergon-collective.sh status
```

> **Note TLS interne** : avec `tls internal`, Caddy génère une autorité de certification locale privée. Sur les postes employés du LAN/VPN, importer le certificat racine Caddy (`docker compose -p ergon_collective_uat exec edge cat /data/caddy/pki/authorities/local/root.crt`) dans le magasin de confiance ou remplacer `tls internal` par un certificat privé d'entreprise.

---

## 4. Mise à jour depuis `main` (sans jamais écraser les données des testeurs)

```bash
cd /opt/ergon-collective-uat-src
git fetch origin main
git pull --ff-only origin main
ERGON_COLLECTIVE_CONFIG_DIR=/etc/ergon-collective-uat \
  bash deploy/collective-uat/ergon-collective.sh update-from-main
```

- `init-config` génère aussi une clé dédiée de chiffrement des sauvegardes (`backup.key`, `chmod 0600`) afin qu'aucun secret (`collective.env`, keyring versionné, certificats de test) ne soit stocké en clair dans les archives de sauvegarde (`secrets.tar.enc`, AES-256-CBC + PBKDF2-SHA256).
- `deploy-off` et `update-from-main` vérifient strictement un checkout propre sur `main` aligné sur `origin/main` (ou un `--approved-sha <40-hex>` explicite), refusent tout arbre sale ou branche inattendue, construisent les images `backend` et `edge` (SPA statique + Caddy 2) avec le même `ERGON_GIT_SHA`, et `status` contrôle en direct le SHA réellement servi par les deux conteneurs.
- `backup` applique une **fenêtre de quiescence explicite** (arrêt temporaire des écrivains applicatifs `edge`/`backend` avec redémarrage garanti par `trap`) afin de garantir un point cohérent entre PostgreSQL (avec `pg_current_wal_lsn()`), les médias privés, le keyring versionné et les certificats de test ; `SHA256SUMS` contrôle l'intégrité du stockage en complément de la quiescence, jamais en remplacement.
- `restore-verify` déchiffre `secrets.tar.enc`, restaure la base dans une base temporaire isolée (`ergon_collective_verify_*`, jamais la base active ni la production), extrait les médias dans un répertoire isolé, vérifie les références documentaires DB ↔ médias, les permissions RBAC des comptes, le déchiffrement des preuves historiques TitanSign et l'état de reprise de l'Outbox.

---

## 5. Sauvegarde, vérification de reprise et supervision

```bash
# Sauvegarde à chaud dédiée (base PG + médias privés + collective.env + SHA256SUMS) :
ERGON_COLLECTIVE_CONFIG_DIR=/etc/ergon-collective-uat \
  bash deploy/collective-uat/ergon-collective.sh backup

# Test de restauration non destructif dans une base temporaire :
ERGON_COLLECTIVE_CONFIG_DIR=/etc/ergon-collective-uat \
  bash deploy/collective-uat/ergon-collective.sh restore-verify \
  /etc/ergon-collective-uat/backups/collective-backup-<TIMESTAMP>

# Supervision & journaux :
ERGON_COLLECTIVE_CONFIG_DIR=/etc/ergon-collective-uat \
  bash deploy/collective-uat/ergon-collective.sh status
ERGON_COLLECTIVE_CONFIG_DIR=/etc/ergon-collective-uat \
  bash deploy/collective-uat/ergon-collective.sh logs backend
```

Planification recommandée sur ErgonServer (cron dédié recette) :
- Sauvegarde quotidienne `backup` à 02h00 avec rétention 14 jours hors répertoire Git.
- Contrôle hebdomadaire `restore-verify` sur la dernière sauvegarde.
- Surveillance `/healthz/` et `/readyz/` via Caddy interne + alerte espace disque.
