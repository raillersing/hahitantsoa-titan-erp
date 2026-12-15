# Runbook — Lanceur de réception utilisateur isolé ERP Ergon (`deploy/uat/ergon-uat.sh`)

Ce lanceur permet au propriétaire et aux testeurs Ergon (Direction, Commercial, Comptabilité, Logistique et compte négatif sans rôle) de démarrer et utiliser une instance **100 % isolée** de l'ERP Ergon pour les 12 domaines UAT (`UAT-01` à `UAT-12`) sans jamais toucher à la production ni au dépôt Git.

## Commande unique de démarrage (Recette OFF immédiate)

```bash
bash deploy/uat/ergon-uat.sh start-off
```

## Commandes disponibles

| Commande | Effet |
|---|---|
| `bash deploy/uat/ergon-uat.sh start-off` | Démarre l'ERP UAT isolé avec **`TITANSIGN_ENABLED=false`** (préserve les dossiers déjà créés après le peuplement initial). |
| `bash deploy/uat/ergon-uat.sh start-on` | Active **TitanSign interne uniquement** dans l'environnement UAT (capture au poste + scan papier, zéro appel externe ; préserve les dossiers déjà créés). |
| `bash deploy/uat/ergon-uat.sh status` | Affiche le SHA Git exact (backend = frontend), l'URL réelle, les ports, le contexte Docker local, les rôles PostgreSQL, le stockage privé et les drapeaux persistés. |
| `bash deploy/uat/ergon-uat.sh stop` | Arrête les processus et conteneurs UAT **sans supprimer** la base, les dossiers testeurs, les médias ni les comptes. |
| `bash deploy/uat/ergon-uat.sh reset --confirm-uat-reset` | Réinitialisation explicite et protégée des seules ressources vérifiées et labellisées de l'instance UAT. |

## Accès et identifiants privés

- **URL de réception** : toujours utiliser l'URL exacte affichée en fin de `start-off` / `start-on` et par `bash deploy/uat/ergon-uat.sh status` (port local libre persisté, ex. `http://127.0.0.1:15173`).
- **Identifiants synthétiques privés (5 profils distincts)** : générés aléatoirement à la première initialisation dans `~/.local/state/ergon-uat/credentials.txt` (`chmod 0600`, hors dépôt Git, jamais affichés dans les journaux) :
  ```bash
  cat ~/.local/state/ergon-uat/credentials.txt
  ```
- **Profils provisionnés et capacités réelles serveur** (aucun compte `is_superuser` / `is_staff`) :
  - `uat_direction` (`owner_manager`) : gérance métier complète (admin collaborateurs, audit, revue 4-yeux, confirmation, finance, stock, logistique, paie).
  - `uat_commercial` (`reservation_sensitive_operator`) : clients, proformas, contrats V1, avenants V2/V3, capture opérateur/client & import scan TitanSign, caisse/logistique opérateur (sans admin identité ni gestion finance).
  - `uat_comptable` (`accountant` + `cashbox_supervisor`) : factures, paiements, avoirs/remboursements, caisse supervisée, rapports financiers et paie.
  - `uat_logistique` (`storekeeper`) : stock, dépôts, disponibilité, préparations, sorties/retours, casse/perte, BL/BR (`403` sur facturation/paiements/admin/contrats — `#1018`).
  - `uat_sans_role` *(aucun rôle)* : compte dédié aux contrôles négatifs UAT-11/UAT-12 (`403` sur administration, audit, facturation, paiements, rapports financiers et écritures sensibles).

## Garanties de sécurité et cohérence

- **Validation avant toute mutation** : `validate_state_dir_safety()` contrôle le chemin canonique, l'absence de lien symbolique, les permissions (`700`/`600`), le propriétaire UID et le marqueur d'instance **avant** tout `mkdir`/`chmod`/écriture, et refuse d'adopter un répertoire tiers non reconnu.
- **Parsing sûr des fichiers d'état** : chargement strict `KEY=VALUE` sur clés autorisées (aucun `source` arbitraire).
- **Daemon Docker local obligatoire** : refuse tout `DOCKER_HOST` ou contexte Docker distant (`tcp://`, `ssh://`, `http(s)://`, `DOCKER_TLS_VERIFY`).
- **Identification stricte des processus** : vérifie PID + UID propriétaire + ligne de commande + variables d'environnement d'instance (`ERGON_UAT_PROC_INSTANCE`, `ERGON_UAT_PROC_STATE_DIR`) avant tout arrêt.
- **Cohérence exacte du code testé** : backend et frontend sont toujours exécutés depuis le **même checkout Git** (SHA affiché dans `status`) ; seuls les `node_modules` compatibles (`package-lock.json` SHA-256 identique) peuvent être réutilisés dans un worktree.
- **Séparation peuplement initial / redémarrages** : les seeders synthétiques ne tournent qu'au premier démarrage (`seeded.marker`) ; `stop` → `start-off` et `start-off` → `start-on` conservent intégralement les dossiers créés par les testeurs.
- **Reset doublement vérifié** : exige `--confirm-uat-reset` et vérifie via `docker inspect` les 4 labels exacts (`com.ergon.uat.managed`, `com.ergon.uat.instance`, `com.ergon.uat.state_dir`, `com.ergon.uat.repo_root`).
