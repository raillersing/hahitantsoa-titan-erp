# Runbook — Lanceur de réception utilisateur isolé ERP Ergon (`deploy/uat/ergon-uat.sh`)

Ce lanceur permet au propriétaire et aux testeurs Ergon (Direction, Commercial, Comptabilité, Logistique) de démarrer et réinitialiser facilement une instance **100 % isolée** de l'ERP Ergon pour exécuter les 12 domaines UAT (`UAT-01` à `UAT-12`) sans jamais toucher à la production ni au dépôt Git.

## Commande unique de démarrage (Recette OFF — recommandée pour commencer)

```bash
bash deploy/uat/ergon-uat.sh start-off
```

## Commandes disponibles

| Commande | Effet |
|---|---|
| `bash deploy/uat/ergon-uat.sh start-off` | Démarre l'ERP UAT isolé avec **`TITANSIGN_ENABLED=false`** (recette générale ERP OFF immédiate). |
| `bash deploy/uat/ergon-uat.sh start-on` | Active **TitanSign interne uniquement** dans l'environnement UAT (capture au poste + scan papier, zéro appel externe). |
| `bash deploy/uat/ergon-uat.sh status` | Affiche l'URL, les ports, les rôles PostgreSQL, le stockage privé, les drapeaux persistés et les conteneurs labellisés. |
| `bash deploy/uat/ergon-uat.sh stop` | Arrête les processus et conteneurs UAT **sans supprimer** la base, les médias ni les comptes. |
| `bash deploy/uat/ergon-uat.sh reset --confirm-uat-reset` | Réinitialisation explicite et protégée des seules ressources labellisées de l'instance UAT. |

## Accès et identifiants privés

- **URL de réception** : affichée à la fin de `start-off` / `start-on` et par `status` (par défaut `http://127.0.0.1:15173`, ou premier port libre persisté automatiquement).
- **Identifiants synthétiques privés (4 profils distincts)** : générés aléatoirement à la première initialisation dans `~/.local/state/ergon-uat/credentials.txt` (`chmod 0600`, hors dépôt Git, jamais affichés dans les journaux) :
  ```bash
  cat ~/.local/state/ergon-uat/credentials.txt
  ```
- **Profils provisionnés** (aucun compte `is_superuser` / `is_staff`) :
  - `uat_direction` (`owner_manager`)
  - `uat_commercial` (`reservation_sensitive_operator`)
  - `uat_comptable` (`accountant` + `cashbox_supervisor`)
  - `uat_logistique` (`storekeeper` — moindre privilège `#1018`)

## Garanties d'isolation vérifiées automatiquement

- PostgreSQL 17.10 (`synchronous_commit=on`) et Redis 7.4.9 dédiés sur réseau Docker interne et ports `127.0.0.1` uniquement.
- Séparation stricte des rôles PostgreSQL : `ergon_uat_migrator` pour les migrations uniquement, **`ergon_uat_app`** (`NOSUPERUSER`) pour l'exécution Django (qualifié automatiquement sur `public` et `titansign` via `require_evidence_runtime_privileges` et `require_operational_runtime_ready`).
- Stockage privé `DJANGO_MEDIA_ROOT` dédié hors dépôt (`~/.local/state/ergon-uat/media`, `chmod 0700`).
- Persistance sûre des ports et drapeaux OFF/ON après fermeture/réouverture du terminal.
- `reset` vérifie le drapeau `--confirm-uat-reset`, le marqueur d'état, le chemin canonique hors dépôt, le propriétaire du répertoire et les **labels Docker exacts** (`com.ergon.uat.managed=true`, `com.ergon.uat.instance`, `com.ergon.uat.state_dir`) — ne supprime jamais par simple préfixe de nom.
