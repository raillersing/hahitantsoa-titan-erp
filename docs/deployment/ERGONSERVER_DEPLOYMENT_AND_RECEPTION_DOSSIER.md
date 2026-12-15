# Dossier de réception et de déploiement ErgonServer — ERP Ergon + TitanSign

Date : 2026-12-15 (actualisé post-fusion `#1008` `93cfe8b9` et `#1018` `2c4057f3`)
Périmètre : Déploiement local-first / auto-hébergé sur **ErgonServer** (Linux / Docker Compose) de l'ERP Hahitantsoa–Titan unifié intégrant ERP-SYNC, le durcissement RBAC `#1018` et TitanSign (désactivé par défaut).
Statut : **PRÉPARATION ET QUALIFICATION EN ENVIRONNEMENT ISOLÉ — AUCUN DÉPLOIEMENT EN PRODUCTION EXÉCUTÉ**.

---

## 1. Architecture cible ErgonServer

| Composant | Rôle | Configuration recommandée |
|---|---|---|
| **Reverse proxy HTTPS (Caddy)** | Terminaison TLS automatique, HSTS, en-têtes sécurité (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`), limite taille upload (`15 MiB`), proxy `/api/` → Django et fichiers statiques frontend | Port `443` (HTTPS) + redirection `80 -> 443`, certificats ACME ou PKI interne Ergon |
| **Application Backend (Django 5.2 + Gunicorn)** | API REST `/api/v1/*` (ERP-SYNC, DEC-009, Titan, Hahitantsoa, `/api/v1/signatures/*`), génération PDF WeasyPrint, vérification `pypdf==6.21.4` / `pyHanko==0.38.2` | Python 3.14, Gunicorn `4` workers sync/gthread, utilisateur non-root, écoute interne `127.0.0.1:8000` |
| **Frontend SPA (Vite / React / TypeScript)** | Build statique servi par Caddy (`frontend/dist/`), zéro secret côté navigateur, cookies session `HttpOnly` + CSRF | Build immuable versionné par SHA Git |
| **Base de données (PostgreSQL 17/18)** | Schéma `public` (ERP principal) + schéma dédié isolé `TITANSIGN_SCHEMA` (par défaut `titansign`), triggers append-only, rôle applicatif dédié à privilèges minimaux | Stockage persistant RAID/ZFS ou disque dédié chiffré, `synchronous_commit = on`, WAL activé |
| **Cache / Anti-brute-force (Redis 8)** | Limitation de tentatives de connexion (`login throttling`) et états éphémères | Mot de passe fort (`REDIS_PASSWORD`), réseau Docker interne non exposé |
| **Stockage privé fichiers (`DJANGO_MEDIA_ROOT`)** | Stockage privé hors webroot des PDF originaux, scans papier signés (`titansign/paper_scans/...`), pièces justificatives | Volume persistant chiffré, permissions `0700` dédiées à l'UID backend, **aucune URL publique permanente** |

---

## 2. Variables d'environnement & gestion des secrets

> **Règle absolue** : aucun secret, mot de passe, clé privée ou fichier `.env` dans le dépôt Git. Provisionner les secrets dans `/etc/ergon-erp/ergon.env` (`chmod 0600`, propriétaire `root:ergon`).

| Variable | Obligatoire | Valeur par défaut / Règle |
|---|---|---|
| `DJANGO_SECRET_KEY` | Oui | Chaîne aléatoire ≥ 64 caractères (`openssl rand -hex 48`) |
| `DJANGO_DEBUG` | Oui | `false` |
| `DJANGO_ALLOWED_HOSTS` | Oui | Domaine exact ErgonServer (ex. `erp.ergon.internal`) |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Oui | `https://erp.ergon.internal` |
| `DJANGO_SECURE_SSL_REDIRECT` | Oui | `true` (derrière Caddy avec `DJANGO_TRUST_X_FORWARDED_PROTO=true`) |
| `DJANGO_SESSION_COOKIE_SECURE` | Oui | `true` |
| `DJANGO_CSRF_COOKIE_SECURE` | Oui | `true` |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` | Oui | Identifiants dédiés hors dépôt (utilisateur applicatif non-superuser) |
| `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD` | Oui | Mot de passe Redis fort |
| `DJANGO_MEDIA_ROOT`, `DJANGO_STATIC_ROOT` | Oui | Chemins absolus sur volumes persistants hors dépôt |
| `DOCUMENT_PDF_GENERATOR_CLASS` | Optionnel | Générateur WeasyPrint réel pour PDF commerciaux |
| `TITANSIGN_SCHEMA` | Oui | `titansign` (jamais `public`, `information_schema` ni `pg_*`) |
| `TITANSIGN_SINGLE_TENANT_ID` | Oui | UUIDv4 fixe unique de l'entreprise Ergon (ne jamais changer après activation) |
| `TITANSIGN_EVIDENCE_WRAPPING_KEY` | Si capture ON | Clé locale 256 bits dédiée conservée hors dépôt (en attente KMS/HSM production) |

### Drapeaux fonctionnels TitanSign (strictement OFF par défaut)

| Drapeau | Valeur initiale déploiement | Condition d'activation |
|---|---|---|
| `TITANSIGN_ENABLED` | **`false`** | Validation humaine + schéma `titansign` migré + sauvegarde vérifiée |
| `TITANSIGN_PAPER_SCAN_ENABLED` | **`false`** | Activation contrôlée après recette métier sur environnement de pré-production |
| `TITANSIGN_EMPLOYEE_CAPTURE_ENABLED` | **`false`** | Activation après revue juridique/consentement interne |
| `TITANSIGN_OPERATIONAL_FREEZE_ENABLED` | **`false`** | Activé conjointement avec `TITANSIGN_ENABLED=true` |
| Wacom physique / Fournisseurs externes (DocuSign/Yousign) / Biométrie (`TS-026/027`) / SaaS (`TS-028/030/031`) | **VERROUILLÉS `False` dans le code** | Hors périmètre déploiement initial Ergon |

---

## 3. Procédure de migration & moindre privilège PostgreSQL

1. **Sauvegarde préalable obligatoire** avant toute migration (en particulier avant la migration irréversible `signatures/0005_projection_and_offline_replay.py` et `0006_paper_scan_submission.py`) :
   ```bash
   pg_dump -Fc -U "$POSTGRES_ADMIN_USER" -f "/backups/ergon-pre-migration-$(date +%Y%m%d-%H%M%S).dump" "$POSTGRES_DB"
   sha256sum /backups/ergon-pre-migration-*.dump > /backups/ergon-pre-migration.sha256
   tar -czf "/backups/ergon-media-$(date +%Y%m%d-%H%M%S).tar.gz" -C "$DJANGO_MEDIA_ROOT" .
   ```
2. **Migrations ERP standard (schéma `public` uniquement — `TitanSignSchemaRouter` ignore `signatures`)** :
   ```bash
   python backend/manage.py migrate --noinput
   python backend/manage.py check --deploy
   ```
3. **Provisioning du rôle runtime non-superuser et migrations dédiées TitanSign (`0001..0006`)** :
   ```sql
   CREATE ROLE titansign_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
   ```
   ```bash
   python backend/manage.py migrate_titansign \
     --schema titansign \
     --create-schema \
     --runtime-role titansign_runtime \
     --apply-grants
   ```
4. **Vérification post-migration (mode OFF)** :
   - Confirmer `GET /healthz/` → `200`, `GET /readyz/` → `200`.
   - Confirmer `GET /api/v1/signatures/status/` (session authentifiée) → `503 {"code": "signature_unavailable"}`.
   - Confirmer aucune table `signatures_*` dans `public`.

---

## 4. Sauvegardes, restauration & distinction des mécanismes de reprise

- **Distinction obligatoire entre sauvegarde physique PITR et sauvegarde logique** :
  - **Sauvegarde physique + archivage WAL (base obligatoire du PITR)** : `pg_basebackup -Ft -z -X fetch -c fast` couplé à `wal_level = replica`, `archive_mode = on`, `archive_command` vérifié et réplication vers un stockage séparé. Permet une restauration à un instant précis (`recovery_target_time` / LSN) sur un nouveau volume PostgreSQL.
  - **Sauvegarde logique complémentaire (`pg_dump -Fc` / `pg_restore`)** : export portable des schémas `public` + `titansign` utile pour les instantanés pré-migration (ex. `pre0005.dump`) et les contrôles logiques. **`pg_dump` ne constitue jamais une base de restauration PITR** et ne permet pas de rejouer des segments WAL.
  - **Médias privés (`DJANGO_MEDIA_ROOT`) et clés** : archivage chiffré lié par un **manifeste commun vérifiable** (point PostgreSQL basebackup+WAL/LSN, archive médias, archive séquestre clés + SHA-256), contrôle de complétude effective des sauvegardes et vérification d'intégrité post-restauration (voir Section 10).
- **Distinction stricte de quatre mécanismes opérationnels différents** :
  1. **Arrêt fonctionnel (`TITANSIGN_ENABLED=false`)** : coupe immédiatement l'exposition des routes `/api/v1/signatures/*` (`503` fail-closed) et masque le panneau TitanSign dans l'interface commerciale. **Ce n'est ni un rollback des migrations SQL ni une annulation des écritures métier déjà commitées.**
  2. **Reprise de l'outbox (`manage.py process_titansign_outbox --actor-id <id>`)** : rejoue de manière idempotente et attribuée les reçus `UNPROJECTED` ou en quarantaine sans restaurer la base.
  3. **Restauration des données** : retour à un point de restauration commun vérifiable par **PITR physique (`pg_basebackup` + WAL)** ou par **dump logique pré-migration (`pg_restore`)**, accompagné de la restauration cohérente de `DJANGO_MEDIA_ROOT` et du séquestre de clés.
  4. **Retour à une version logicielle antérieure** : redéploiement d'une image applicative/build SHA antérieur compatible avec le schéma PostgreSQL en place (ou restauré conjointement si une migration irréversible a été appliquée).

---

## 5. Supervision, journaux et contrôles de santé

- **Sondes** :
  - `/healthz/` : vivacité processus Django.
  - `/readyz/` : connectivité réelle PostgreSQL + Redis.
  - `/metrics/` : métriques techniques exposées uniquement sur réseau interne / supervision (jamais sur Internet public).
- **Journaux structurés** :
  - `DEBUG=false` active le formateur `jsonlike` (`level`, `time`, `logger`, `module`, `message`).
  - **Hygiène stricte** : zéro jeton de session, zéro défi TitanSign, zéro octets PDF ou secret dans les logs.
- **Alertes obligatoires (exploitation & sauvegardes)** :
  - **Retard et erreurs d'archivage WAL** : surveillance continue de `pg_stat_archiver` (`failed_count > 0`, `last_failed_wal IS NOT NULL`, âge de `last_archived_time > 15 min` en activité).
  - **Retard de réplication des médias privés** : alerte si la synchronisation chiffrée de `DJANGO_MEDIA_ROOT` échoue ou dépasse la fenêtre RPO cible, ou si un contrôle SHA-256 diverge.
  - **Capacité disque** : alerte prévention à `75 %` et critique à `85 %` sur les volumes PostgreSQL (`PGDATA`), archive WAL, `DJANGO_MEDIA_ROOT` et dépôt de sauvegarde locale.
  - **Santé applicative** : hausse anormale d'erreurs HTTP `5xx`, échec `/readyz/`, ou événements `titansign` en quarantaine outbox (`state = 'quarantined'`).

---

## 6. Plan de recette utilisateur et formation Ergon

| Étape | Acteurs Ergon | Scénarios à valider en pré-production avant passage en production |
|---|---|---|
| **Recette 1 — Non-régression OFF** | Direction, Commercial, Comptable, Logistique | Parcours complets Titan & Hahitantsoa avec `TITANSIGN_ENABLED=false` : proformas, contrats, acomptes, confirmation, factures, préparations, sorties, retours, casse, clôture. Vérification que l'interface commerciale validée est strictement identique. |
| **Recette 2 — Signature interne & scan papier ON** | Commercial (opérateur) + Gérant/Direction (réviseur indépendant) | Sur dossier synthétique Titan puis Hahitantsoa : génération contrat → demande signature → capture interne → import PDF signé papier → refus auto-revue (`403`) → revue indépendante → vérification `contract_signed_at`, téléchargement PDF original/signé vérifié par SHA-256, historique des preuves. |
| **Recette 3 — Avenants & logistique** | Commercial, Magasinier, Direction | Émission avenant V2/V3, invalidation des anciennes demandes, contrôle d'accès magasinier (autorisé sur bon de livraison/retour, refusé `403` sur contrat commercial). |
| **Formation opérateurs (2 h)** | Équipe commerciale & direction | Règles d'immuabilité des PDF, séparation opérateur / réviseur indépendant (quatre yeux), conduite à tenir en cas de révision obsolète (`409`) ou PDF corrompu (`400`). |

---

## 7. Décisions humaines requises avant mise en production

1. ~~Validation humaine et fusion de la PR d'intégration unifiée sur `main` + vérification CI exacte verte.~~ **Réalisé** : `#1008` fusionnée (`93cfe8b9`, CI `49493039305` & `49493408935` vertes) et `#1018` RBAC fusionnée (`2c4057f3`, CI `49503061795` verte).
2. **Arbitrage propriétaire D1–D4** (RPO 15 min / RTO 2 h, gestion/séquestre/limite rotation clés, stratégie 3-2-1 + WAL + exercice mensuel, exception documentée D4 sur migrations irréversibles `0005`/`0006`).
3. **Validation juridique, CMIL & conservation (D5–D7)** sur la durée légale de conservation, les textes de consentement `v1` et la portée probante de l'identification assistée au comptoir (`counter_operator_verified_reference`).
4. **Recette utilisateur signée (D8) & décision de déploiement/pilote (D9)** : exécution UAT-01 à UAT-12 par les équipes Ergon, puis décision écrite de déploiement initial (`TITANSIGN_ENABLED=false`) et ultérieurement d'activation pilote.
5. **Hors déploiement initial (optionnel ultérieur)** : fourniture du matériel physique, pilotes et licences Wacom STU ou contrats sandbox/production de fournisseurs externes qualifiés (DocuSign / Yousign).

## 8. Contre-revue Codex et critères de réception restant à démontrer

La base de qualification est le SHA `67a9bbf9f36cf3cee312ec0a88724bfc42b2e2e2`
de [#1008](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1008).
Le [run de référence](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/49375290903)
a exécuté avec succès la recette navigateur ERP existante. Les écrans commerciaux
TitanSign restent qualifiés en Chromium avec des réponses API simulées. La recette
ERP du run utilise Django et PostgreSQL, avec TitanSign désactivé par défaut.

Le [delta #1010](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1010)
au SHA `991dfb86bc426b59ce36f60af837d3e1859ba5ea` recharge la politique figée
à l'émission et restaure le chemin de recherche PostgreSQL à la sortie d'une
opération TitanSign. Quatre tests ciblés et trois scénarios de transaction sur
PostgreSQL 17.10 isolé ont réussi. Le test HTTP unifié local a dépassé sa limite
de 180 secondes sans verdict fonctionnel. Le [run du delta](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/49378187717)
est la référence de CI pour ce SHA.

| Réserve | Critère de réception |
|---|---|
| R01 | Exécuter Titan et Hahitantsoa en Chromium connecté aux API réelles, OFF puis ON, et conserver trois passages consécutifs sans retry pour les scénarios instables. |
| R02 | Vérifier les proformas successives, la version courante V1, les avenants V2/V3, les pièces et empreintes historiques, la facturation, le règlement et les mouvements logistiques sur les vrais dossiers ERP synthétiques. |
| R03 | Prouver séparément signature interne et scan papier jusqu'au reçu de projection. Conserver le consentement et les preuves de tous les rôles requis. Vérifier la correspondance exacte entre la revue papier ERP-SYNC et le reçu TitanSign pour les avenants. |
| R04 | Exécuter les requêtes runtime avec le rôle applicatif restreint. Vérifier le registre public et le registre dédié séparément, les triggers, les privilèges applicatifs et le comportement en concurrence et après rollback. |

Les restaurations historiques pré-0005 et post-0006 restent des preuves de
laboratoire. La réception exige une restauration intégrée PostgreSQL et médias
sur une copie ERP représentative autorisée, une comparaison des empreintes et
des états ERP, puis un exercice de reprise. Mesurer RPO et RTO pendant l'exercice
et soumettre les cibles opérationnelles à acceptation séparée.

ErgonServer conserve les drapeaux OFF de la section 2. L'activation requiert les
preuves R01 à R04 applicables, la CI du SHA fusionné, la recette utilisateur et
les décisions de la section 7. Aucun déploiement de production n'est couvert par
cette contre-revue.

### Consentement de capture interne

Pour la capture opérateur, la session fournit le texte, sa version et son empreinte.
Le formulaire affiche ce texte avec une case décochée par défaut. La soumission
est refusée si son empreinte de consentement est absente ou différente. Les deux
deltas doivent être livrés ensemble. [Backend #1010](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1010)
et [frontend #1012](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1012).

Le reçu de capture conserve une empreinte liée au consentement de l'opérateur
authentifié. La preuve de consentement du client, la finalisation autonome et
la reprise de la projection après redémarrage restent des critères de réception.

---

## 9. Clôture technique ONE GO — Levée des réserves R01–R04 & parcours autonome

Travaux consolidés sur la PR unifiée [#1008](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1008) (intégrant les deltas Codex `#1010`, `#1011` et `#1012` sur `main` `c2a40423544f3e1ddf7e5dac1a463c16f753163c`) :

- **Parcours interne autonome complet (opérateur + client au poste, sans scan papier requis)** :
  - Consentements immuables distincts opérateur et client (`v1`), case décochée par défaut, refus serveur si empreinte absente/divergente ; contrôle anti-substitution opérateur → client (`client_confirmation` vérifiée contre `draft.customer`, `actor_ref=employee-<pk>` distinct de `signer_ref=customer-<id>`, `identification_level=counter_operator_verified_reference`).
  - Aperçu exact du PDF original avant signature (`GET /pdf/original/` avec `_PDFBinaryRenderer`), authentification session+CSRF raw-stream (`RawStreamSessionAuthentication` préservant `parser_classes = []` et la vérification `X-CSRFToken`).
  - Estampillage visuel déterministe `pypdf` (`pdf_visual_stamper.py`) préservant pages, montants et clauses originales et mentionnant explicitement « Signature visuelle interne » (jamais QES/PAdES/biométrie), stockage privé immuable, manifeste canonique + outbox + projection ERP-SYNC atomique, et commande durable de reprise `manage.py process_titansign_outbox`.
- **R01 (Chromium connecté OFF & ON, zéro mock `page.route`)** : qualifié sur Chromium → Vite → Django → PostgreSQL 17.10 réel (`e2e/titansign-connected-erp-acceptance.spec.ts`) en mode OFF (`TITANSIGN_ENABLED=0`, UI commerciale préservée, zéro montage TitanSign) puis ON (`TITANSIGN_ENABLED=1`, signature autonome Titan + Hahitantsoa + scan papier avec réviseur distinct, `contract_signed_at` vérifié dans PostgreSQL sur les 3 dossiers) + 3/3 passages consécutifs `--retries=0` (`titansign-visual-fixture.spec.ts` + `titansign-erp-commercial-screens.spec.ts`).
- **R02 (Recette commerciale complète Titan & Hahitantsoa sur vrais services ERP-SYNC)** : qualifié dans `tests/backend/test_titansign_amendments_and_commercial_uat_postgresql.py` (proformas P1/P2/P3, refus signature sur proforma, contrat V1 modifié + invalidation ancienne demande, signature autonome V1, acompte + confirmation DEC-009, avenant V2 autonome, avenant V3 échange d'articles à montant constant par scan papier + revue indépendante, facturation + solde, BL et BR signés autonomement, clôture et 5/5 preuves projetées).
- **R03 (Preuves séparées signature interne vs scan papier)** : qualifiées séparément dans `test_titansign_autonomous_internal_finalization_postgresql.py` et `test_titansign_amendments_and_commercial_uat_postgresql.py`, en conservant intégralement le contrat `#1005` (`ContractScanReview`) pour les avenants papier.
- **R04 (Rôle PostgreSQL applicatif restreint & isolation `django_migrations`)** : qualifié dans `tests/backend/test_titansign_restricted_role_runtime_postgresql.py` en connectant Django avec un rôle dédié `NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS` (vérification `current_user`/`usesuper=False`, `require_evidence_runtime_privileges`, `require_operational_runtime_ready`, refus `UPDATE`/`DELETE` sur les 3 tables immuables, isolation des tables `django_migrations`, restauration `search_path` en succès/erreur/rollback).
- **Diagnostic G3 (timeout 180 s local)** : instrumenté avec `pg_stat_activity` + checkpoints ; **zéro verrou ni interblocage PostgreSQL** — le dépassement local provenait exclusivement de l'application à froid des ~125 migrations ERP sur hôte WSL fortement chargé (`load average 14,54`, `36` conteneurs Docker).
- **Exercice sauvegarde/restauration 3 états (LOT K)** : dump PostgreSQL `1,758 s` (`SHA-256 f2daf2a2...`) + archive médias (`SHA-256 6ce92008...`), restauration propre `11,364 s`, reprise vérifiée des 3 états en vol (opérateur seul repris par client, finalisé `UNPROJECTED` repris par `process_titansign_outbox`, PDF déjà projeté vérifié par SHA-256).
- **Qualification sécurité & concurrence F01–F03 (post-revue `#7724398190`)** :
  - **F01 (Consentement immuable)** : `expected_consent_sha_by_role` obligatoire dans `finalize_native_signature_request` et transmis explicitement par `submit()` et `finalize_request()`, avec recomputation cryptographique effective de `consent_fingerprint(...)` et de `SignatureConsumptionReceipt.fingerprint` contre la version figée et `titansign.session_consent_recorded`.
  - **F02 (Identité effective du signataire client & limite d'identification)** : liaison cryptographique (`counter_identity_sha256`) sur la session, le consentement, la preuve et le PDF final (`WinAnsiEncoding` préservant les accents français, nom réel + qualité du représentant + entreprise représentée + opérateur accompagnateur). **Limite explicite** : le niveau `counter_operator_verified_reference` correspond à une identification assistée au comptoir par l'opérateur Ergon ; il ne constitue ni une authentification indépendante du signataire ni une signature électronique qualifiée (QES/PAdES).
  - **F03 (Ordre canonique des verrous & concurrence PG)** : verrouillage global harmonisé `Draft -> DocumentInstance -> SignatureRequest -> SignatureParticipant -> SignatureSession` sur `issue()`, `submit()`, `finalize_native_signature_request()` et `process_titansign_outbox`, qualifié sans deadlock (`40P01`) sous contention multi-thread PostgreSQL (`test_titansign_f01_f02_f03_security_concurrency_postgresql.py`).

> **Rappel permanent** : `TITANSIGN_ENABLED` reste `False` par défaut sur `main` (`2c4057f381a4556b55af698b6d0cc9c20ea1e815`, incluant `#1008` `93cfe8b9` et `#1018` RBAC `2c4057f3`). La recette utilisateur Ergon, l'avis juridique/CMIL, l'arbitrage D1–D9 et le matériel Wacom/KMS production restent des décisions humaines distinctes (aucun déploiement en production exécuté).

---

## 10. Qualifications techniques D1–D4 (mesures isolées) et procédure de réception

> **Statut** : qualifications exécutées en environnement Docker/PostgreSQL 17.10 isolé le 2026-12-15 (`erp-d1-d2-d3-d4-pitr-key-qualification-v6-20261215-122042.log` et `erp-d4-pre0005-restore-proof-20261215-122424.log`). Ces mesures de laboratoire ne valent pas engagement production tant qu'elles ne sont pas reproduites et approuvées sur l'hôte ErgonServer réel. Les décisions **D5 à D9** restent des validations humaines métier et juridiques distinctes.

### D1 — Sauvegarde physique PostgreSQL, archivage WAL et PITR (cibles proposées : RPO 15 min, RTO 2 h)

- **Distinction stricte** : le PITR repose exclusivement sur une **sauvegarde physique (`pg_basebackup -Ft -z -X fetch -c fast`)** combinée aux segments WAL archivés (`wal_level = replica`, `archive_mode = on`, `archive_command`). La sauvegarde logique (`pg_dump -Fc` / `pg_restore`) est complémentaire (exports portables, instantanés pré-migration) et **ne permet jamais de rejouer des WAL**.
- **Limite critique de `archive_timeout = 900`** : `archive_timeout = 900` force uniquement la bascule d'un segment WAL actif au bout de 15 minutes ; **il ne garantit pas à lui seul un RPO de 15 minutes**. Le RPO réel dépend en outre : (1) du succès et du débit d'exécution d'`archive_command` vers un stockage séparé, (2) de l'absence d'erreurs dans `pg_stat_archiver` (`failed_count = 0`), (3) de l'espace disque disponible sur le volume d'archive WAL, et (4) du délai de réplication chiffrée des fichiers privés `DJANGO_MEDIA_ROOT`.
- **Point de restauration commun vérifiable (DB + Médias + Clés — sans jamais se limiter à `T_media >= T_recovery`)** :
  1. **Manifeste commun obligatoire** : chaque point de reprise doit être consigné dans un manifeste commun vérifié par SHA-256 associant explicitement : (a) l'identifiant du `pg_basebackup`, la plage WAL et le point cible PostgreSQL (`recovery_target_time` / `recovery_target_lsn`), (b) l'archive chiffrée `DJANGO_MEDIA_ROOT` et son inventaire de fichiers/SHA-256, et (c) l'archive chiffrée de séquestre des clés correspondant aux `key_ref` référencés.
  2. **Complétude effective des sauvegardes (insuffisance de la seule horloge)** : la seule condition chronologique `T_media >= T_recovery` **ne garantit jamais à elle seule** la cohérence DB/médias (un fichier non vidé sur disque, exclu, tronqué, corrompu ou une copie interrompue brise la cohérence même avec un horodatage ultérieur). La complétude effective exige : `pg_stat_archiver.failed_count = 0`, code de retour `0` vérifié sur `pg_basebackup`, `archive_command` et l'archivage chiffré des médias, contrôle de taille et SHA-256 des archives, et absence d'écart d'inventaire.
  3. **Contrôles d'intégrité post-restauration obligatoires** : après promotion PostgreSQL et restauration des médias et des clés, vérifier systématiquement : (a) l'existence physique sur disque **et** l'empreinte SHA-256 (`pdf_content_checksum` / `content_checksum`) de **100 %** des `DocumentInstance` référencés en base, (b) l'intégrité des montants/paiements/mouvements de stock et des triggers append-only (`titansign`), et (c) le déchiffrement effectif des preuves TitanSign avec les clés restaurées.
- **Mesures réelles obtenues en environnement isolé (PostgreSQL 17.10, `synchronous_commit = on`)** :
  - `pg_basebackup -Ft -z -X fetch -c fast` (`55 525 kB`) : **`4,397 s`**
  - `pg_dump -Fc` logique complémentaire : **`0,696 s`**
  - Archive chiffrée `DJANGO_MEDIA_ROOT` (`AES-256-CBC` + PBKDF2 200 000 itérations) + manifeste SHA-256 : **`0,331 s`**
  - `pg_stat_archiver` : **`5` WAL archivés, `0` échec**, latence technique d'archivage local observée **`~0,02 s`** après bascule manuelle `pg_switch_wal()`. **Précision critique** : cette latence mesurée après `pg_switch_wal()` **ne constitue pas un RPO réel** ; le RPO réel en exploitation dépend de la cadence d'archivage sous charge réelle, de la réussite d'`archive_command`, de la réplication chiffrée des médias et de la copie hors site.
  - **Restauration complète PITR vers `T_recovery` (`0/40115B8`) + médias chiffrés + clé séquestrée** : **RTO mesuré en labo = `6,561 s`** (`pitr_pre_target_intact=True`, ligne accidentelle post-`T_recovery` absente, paiement confirmé + mouvement de stock + contrat PDF + reçu HTML tous vérifiés SHA-256, `15` triggers append-only intacts, `process_titansign_outbox --actor-id` `OK`).

### D2 — Qualification réelle de la gestion des clés & limites honnêtes de rotation

- **Mécanisme actuellement implémenté dans le code (`evidence_crypto.py`, `evidence_keys.py`, `erp_runtime_gateway.py`)** :
  - Chiffrement par enveloppe (`titansign-envelope-v1`) : DEK aléatoire 256 bits par artefact (`AES-256-GCM`, nonce 96 bits), enveloppement RFC 3394 (`AES-256-KW`), authentification AAD incluant `[version, "AES-256-GCM", "AES-256-KW", key_ref, manifest_sha256]`.
  - Fournisseur runtime actuel (`_LocalDerivedEvidenceKeyProvider`) : dérivation déterministe `HMAC-SHA256(TITANSIGN_EVIDENCE_WRAPPING_KEY, "titansign-local-kek-v1:<tenant_id>:<key_ref>")` à partir d'**une seule graine statique** (`TITANSIGN_EVIDENCE_WRAPPING_KEY`, `key_ref = "ergon_local_v1"`).
- **Ce qui est qualifié et supporté aujourd'hui (testé avec clés synthétiques)** :
  - Génération hors dépôt (`openssl rand -hex 32`), injection runtime via `/etc/ergon-erp/ergon.env` (`chmod 0600`), séquestre chiffré hors ligne (`AES-256-CBC` PBKDF2 200k + SHA-256), restauration exacte depuis séquestre et **déchiffrement vérifié des preuves anciennes `ergon_local_v1`**.
  - Protocole `EvidenceKeyProvider` (`KeyState.ACTIVE` / `KeyState.DECRYPT_ONLY` / `KeyState.REVOKED`) vérifié en test synthétique multi-version (`ergon_local_v1` en `DECRYPT_ONLY` + `ergon_local_v2` en `ACTIVE`) sans aucune mutation des preuves append-only.
- **Mécanismes NON encore supportés en runtime (documentés explicitement — ne pas contourner)** :
  1. **Ré-enveloppement en place des preuves immuables : NON SUPPORTÉ et incompatible avec l'architecture append-only** (`SignatureEvidenceRecord` est protégé par triggers PostgreSQL interdisant `UPDATE`/`DELETE`, et `key_ref` est lié dans l'AAD AES-GCM). Ne jamais désactiver les triggers ni modifier des lignes de preuves historiques.
  2. **Rotation de graine sur `_LocalDerivedEvidenceKeyProvider` : NON SUPPORTÉE en l'état** — démontré par test (`single_seed_overwrite_breaks_v1_proved=True`) : remplacer `TITANSIGN_EVIDENCE_WRAPPING_KEY` par une nouvelle valeur rend les preuves historiques `ergon_local_v1` illisibles (`SignatureLifecycleError`).
  3. **Adaptateur KMS/HSM externe & keyring multi-graines runtime** : l'interface `EvidenceKeyProvider` est prête, mais aucun backend KMS/HSM ni keyring multi-versions (`TITANSIGN_EVIDENCE_WRAPPING_KEYS_BY_REF`) n'est encore branché en runtime. **Règle d'exploitation immédiate** : ne jamais remplacer `TITANSIGN_EVIDENCE_WRAPPING_KEY` en production tant qu'un keyring multi-graines `DECRYPT_ONLY` ou un adaptateur KMS externe n'a pas été implémenté et qualifié ; conserver le séquestre chiffré de la graine initiale intact.

### D3 & D4 — Stratégie 3-2-1, exercice mensuel et exception documentée `0005` / `0006`

- **Stratégie 3-2-1** : (1) volumes chiffrés en production sur ErgonServer, (2) sauvegarde locale chiffrée (`pg_basebackup` + WAL continu + `pg_dump -Fc` quotidien + archive chiffrée `DJANGO_MEDIA_ROOT` + manifestes SHA-256) sur disque séparé, (3) réplication chiffrée hors site / hors ligne (NAS distant ou support externe alterné).
- **Exercice mensuel de restauration** : rejouer la procédure complète (base PITR + médias chiffrés + séquestre de clé + vérification SHA-256 de tous les documents + contrôle paiements/stock + `process_titansign_outbox --actor-id`) sur un conteneur isolé et archiver le RTO mesuré.
- **Exception D4 (`signatures/0005` et `0006` — Gate G1)** :
  - Les critères officiels de **G1** (`docs/audits/titansign/00_MASTER_PLAN.md`) ne sont pas modifiés.
  - **Une sauvegarde/restauration pré-`0005` ne constitue pas une migration réversible.** Elle est soumise au propriétaire comme **exception documentée D4**, appuyée par la preuve fraîche sur PostgreSQL 17.10 isolé (`erp-d4-pre0005-restore-proof-20261215-122424.log`) : dump pré-`0005` (`0004_operational_document_revision`) en **`0,478 s`** (`SHA-256 71b557c3f4b8f019...`), montée irréversible `0005`+`0006` (`6` migrations + `44` grants), puis restauration propre dans une base fraîche en **`6,216 s`** (`4` migrations restaurées, `0` table `signatures_*` dans `public`).

---

## 11. Préparation d'infrastructure ErgonServer (LOT H — hors production)

### 11.1 Inventaire non destructif de l'hôte de qualification disponible (WSL2 local — non ErgonServer prod)

- **Plateforme qualifiée en labo** : Linux WSL2 (`6.6.114.1`), `8` vCPU, `31 GiB` RAM (`27 GiB` disponibles), `1 007 GiB` disque (`797 GiB` libres), Docker `29.8.2`, Docker Compose `v5.6.0`, images locales vérifiées (`postgres:17.10-bookworm`, `redis:7.4.9-alpine`, `caddy:2`).
- **Avertissement explicite** : cet inventaire porte sur le poste de qualification local et **ne qualifie pas encore le matériel ni les disques d'ErgonServer production** pour le RPO 15 min / RTO 2 h.

### 11.2 Dimensionnement, architecture Docker & checklists ErgonServer

- **Espace disque minimal recommandé (ErgonServer)** :
  - `PGDATA` (`public` + `titansign`) : `20 Go` initiaux (croissance estimée ~2–5 Go/an selon volume PDF/audit).
  - Archive WAL locale (7 jours de rétention locale + réplication hors site) : `30 Go` dédiés sur partition/volume séparé.
  - `DJANGO_MEDIA_ROOT` (PDF commerciaux + scans papier, max 10 Mio/scan) : `50 Go` dédiés chiffrés (`0700`).
  - Dépôt local de sauvegardes (`pg_basebackup` + `pg_dump` + archives médias chiffrées) : `>= 2x` la somme `PGDATA + MEDIA_ROOT` (`>= 150 Go` recommandés), complété par un support hors site.
- **Checklist de sécurité avant mise en service** :
  - [ ] `/etc/ergon-erp/ergon.env` hors dépôt, `chmod 0600`, propriétaire `root:ergon`, `DJANGO_DEBUG=false`, `DJANGO_SECRET_KEY >= 64` car.
  - [ ] Caddy HTTPS uniquement (`443` + redirection `80 -> 443`, HSTS, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, upload borné `15 MiB`).
  - [ ] PostgreSQL (`127.0.0.1` / réseau interne Docker uniquement, `synchronous_commit=on`, rôle `titansign_runtime` `NOSUPERUSER`), Redis avec mot de passe fort non exposé.
  - [ ] `DJANGO_MEDIA_ROOT` hors webroot (`0700`), zéro URL publique permanente, zéro secret dans les logs.
  - [ ] Drapeaux initiaux confirmés : `TITANSIGN_ENABLED=false` ; Wacom physique, fournisseurs externes, biométrie `TS-026/027`, SaaS `TS-028/030/031` verrouillés OFF.
- **Checklist de réception technique ErgonServer (à exécuter sur l'hôte cible avant ouverture)** :
  - [ ] Déploiement de la release `main` exacte (SHA consigné) en mode `TITANSIGN_ENABLED=false`.
  - [ ] Exécution `migrate`, `check --deploy`, `migrate_titansign` après dump vérifié pré-`0005`.
  - [ ] Contrôle `/healthz/` (`200`), `/readyz/` (`200`), `/api/v1/signatures/status/` (`503` en mode OFF).
  - [ ] Exécution d'un exercice complet `pg_basebackup` + WAL PITR + médias chiffrés + séquestre de clé sur l'hôte ErgonServer réel et consignation des RPO/RTO réels mesurés.
  - [ ] Vérification des alertes (`pg_stat_archiver`, disque, réplication médias, `5xx`, quarantaine outbox) et signature du PV de réception utilisateur + fiche décisions D1–D9.
