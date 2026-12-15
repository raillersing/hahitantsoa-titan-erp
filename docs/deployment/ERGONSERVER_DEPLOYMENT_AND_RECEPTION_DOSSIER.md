# Dossier de réception et de déploiement ErgonServer — ERP Ergon + TitanSign

Date : 2026-12-14  
Périmètre : Déploiement local-first / auto-hébergé sur **ErgonServer** (Linux / Docker Compose) de l'ERP Hahitantsoa–Titan unifié intégrant ERP-SYNC et TitanSign (désactivé par défaut).  
Statut : **PRÉPARATION UNIQUEMENT — AUCUN DÉPLOIEMENT EN PRODUCTION EXÉCUTÉ**.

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

## 4. Sauvegardes, restauration & plan de retour arrière (Rollback)

- **Politique de sauvegarde recommandée (RPO/RTO à arbitrer par le propriétaire)** :
  - Dump PostgreSQL quotidien (`pg_dump -Fc`, incluant `public` + `titansign`) + archivage WAL continu pour PITR si RPO < 15 min requis.
  - Synchronisation chiffrée horaire/quotidienne de `DJANGO_MEDIA_ROOT` (PDF originaux + scans papier) avec manifeste SHA-256 (`operations/recovery_manifest.py`).
  - Rétention hors site / hors ligne (règle 3-2-1), test de restauration mensuel sur base isolée.
- **Plan de rollback applicatif** :
  - **Désactivation immédiate sans perte de données** : repasser `TITANSIGN_ENABLED=false` et redémarrer le service backend → toutes les routes `/api/v1/signatures/*` repassent instantanément en `503` fail-closed et les écrans commerciaux Titan/Hahitantsoa reviennent 100 % à leur comportement historique validé.
  - **Rollback avant migration irréversible `0005`** : restaurer le dump `pre0005.dump` vérifié par SHA-256 (procédure qualifiée en LOT H sur PostgreSQL 17 — voir `docs/runbooks/titansign-recovery-candidate.md`).

---

## 5. Supervision, journaux et contrôles de santé

- **Sondes** :
  - `/healthz/` : vivacité processus Django.
  - `/readyz/` : connectivité réelle PostgreSQL + Redis.
  - `/metrics/` : métriques techniques exposées uniquement sur réseau interne / supervision (jamais sur Internet public).
- **Journaux structurés** :
  - `DEBUG=false` active le formateur `jsonlike` (`level`, `time`, `logger`, `module`, `message`).
  - **Hygiène stricte** : zéro jeton de session, zéro défi TitanSign, zéro octets PDF ou secret dans les logs.
- **Alertes minimales** :
  - Échec de sauvegarde quotidienne ou écart SHA-256 du manifeste.
  - Saturation disque > 80 % sur volumes PostgreSQL ou `DJANGO_MEDIA_ROOT`.
  - Hausse anormale d'erreurs HTTP `5xx` ou événements `titansign` en quarantaine outbox (`state = 'quarantined'`).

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

1. Validation humaine et fusion de la PR d'intégration unifiée sur `main` + vérification CI exacte verte.
2. Approbation juridique / CMIL sur la conservation des preuves de signature et l'usage de la capture visuelle interne.
3. Arbitrage propriétaire des objectifs RPO/RTO et du support de sauvegarde hors site sur ErgonServer.
4. Fourniture (si souhaitée ultérieurement) du matériel physique, des pilotes et licences Wacom STU ou des contrats sandbox/production de fournisseurs externes qualifiés (DocuSign / Yousign).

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

> **Rappel permanent** : `TITANSIGN_ENABLED` reste `False` par défaut sur `main` (`93cfe8b97dd734c70009910caa414e8dc02712d7`, CI post-fusion `49493039305` et `49493408935` vertes). La recette utilisateur Ergon, l'avis juridique/CMIL, l'arbitrage D1–D9 et le matériel Wacom/KMS production restent des décisions humaines distinctes (aucun déploiement en production exécuté).

---

## 10. Propositions techniques détaillées ErgonServer (D1–D4) et procédure de réception isolée

> **Statut** : propositions techniques mesurées en laboratoire et prêtes pour approbation humaine — **non appliquées en production**. Les décisions **D5 à D9** (conservation légale, portée probante de `counter_operator_verified_reference`, avis juridique/CMIL, signature du PV de recette utilisateur et activation pilote TitanSign) demeurent des décisions humaines métier/juridiques distinctes.

### D1 — Objectifs proposés : RPO = 15 minutes, RTO = 2 heures

| Paramètre | Proposition technique | Mesure labo de référence (non contractuelle en prod) | Validation restante avant production |
|---|---|---|---|
| **RPO = 15 min** | PostgreSQL en mode `archive_mode = on`, `wal_level = replica`, `archive_timeout = 900` (15 min max par segment WAL archivé hors hôte) + synchronisation incrémentale chiffrée toutes les 15 min de `DJANGO_MEDIA_ROOT` avec vérification SHA-256. | `synchronous_commit = on` vérifié sur PG 17.10 isolé ; zéro perte de transaction validée. | Mesurer le débit d'archivage WAL + sync `MEDIA_ROOT` sur le disque et le réseau réels d'ErgonServer. |
| **RTO = 2 h** | Restauration en 4 étapes chronométrées : (1) provisionnement volumes/conteneurs (`15 min`), (2) restauration `pg_basebackup` / `pg_dump -Fc` + rejeu WAL PITR (`45 min`), (3) restauration `DJANGO_MEDIA_ROOT` + contrôle SHA-256 (`30 min`), (4) contrôle `/healthz/`, `/readyz/`, `process_titansign_outbox --dry-run` et reprise service (`30 min`). | Drill isolé PG 17 + médias (LOT K, 3 états en vol) : dump `1,758 s`, restauration complète `11,364 s`. | Chronométrer une restauration complète sur copie représentative d'ErgonServer et consigner le RTO réel mesuré. |

### D2 — Gestion sécurisée des clés, séquestre chiffré et rotation

- **Clé de chiffrement d'enveloppe (`TITANSIGN_EVIDENCE_WRAPPING_KEY`)** :
  - Génération hors dépôt : 256 bits aléatoires (`openssl rand -hex 32`), stockée exclusivement dans `/etc/ergon-erp/ergon.env` (`chmod 0600`, propriétaire `root:ergon`, jamais dans Git, jamais dans les logs ni les sauvegardes en clair).
  - **Séquestre chiffré (escrow)** : export unique sur support chiffré hors ligne (clé USB chiffrée LUKS ou archive `age`/`gpg` à double garde-fou direction), stocké en coffre physique distinct d'ErgonServer, avec checksum vérifié.
  - **Procédure de rotation** : (1) sauvegarde vérifiée préalable, (2) préparation d'une clé de version `N+1` dans un gestionnaire de versions de clé (ou KMS/HSM cible), (3) ré-enveloppement atomique contrôlé des DEK en base isolée/fenêtre de maintenance, (4) vérification lecture/empreinte des preuves existantes, (5) archivage sécurisé de l'ancienne enveloppe avant révocation. Aucune rotation destructive sans test de restauration préalable.

### D3 — Sauvegarde 3-2-1, archivage WAL, cohérence médias et exercice mensuel

- **Règle 3-2-1** :
  1. Copie 1 : base et `DJANGO_MEDIA_ROOT` en production sur ErgonServer (volumes chiffrés).
  2. Copie 2 : sauvegarde locale quotidienne chiffrée (`pg_dump -Fc` `public` + `titansign` + archive WAL + snapshot `DJANGO_MEDIA_ROOT` + manifeste SHA-256 `operations/recovery_manifest.py`) sur disque dédié séparé.
  3. Copie 3 : réplication chiffrée hors site / hors ligne (NAS distant ou disque externe alterné).
- **Cohérence DB / médias** : les fichiers PDF de `DJANGO_MEDIA_ROOT` sont écrits en mode immuable (append-only, jamais écrasés en place) ; un instantané `MEDIA_ROOT` pris **après** le point de reprise WAL PostgreSQL garantit que chaque `pdf_storage_path` référencé en base existe sur disque et correspond à son `pdf_content_checksum` SHA-256.
- **Exercice mensuel de restauration** : planifier une restauration automatisée mensuelle dans un conteneur isolé (`ergon-restore-drill`), vérifiant : nombre de tables `public` + `titansign`, triggers append-only actifs, empreintes SHA-256 des PDF stockés, `GET /healthz/` & `/readyz/`, et journalisation du temps mesuré (RTO observé).

### D4 — Exception documentée pour les migrations irréversibles `0005` / `0006` (Gate G1)

- **Constat factuel** : les migrations `signatures/0005_projection_and_offline_replay.py` et `signatures/0006_paper_scan_submission.py` créent des structures et triggers append-only irréversibles.
- **Principe d'honnêteté G1** : conformément à `00_MASTER_PLAN.md`, une procédure de sauvegarde/restauration **ne constitue pas** une preuve de migration réversible.
- **Exception proposée à validation humaine** : accepter l'irréversibilité de `0005`/`0006` sous condition impérative de (1) exécuter le dump pré-`0005` vérifié par SHA-256 avant toute montée de version, (2) conserver la preuve qualifiée de restauration pré-`0005` (`docs/runbooks/titansign-recovery-candidate.md`) et la rejouer sur copie représentative ErgonServer avant la mise en service, et (3) isoler intégralement les migrations `signatures` dans le schéma `titansign` (`0` table `signatures_*` dans `public`).

### Procédure reproductible de démarrage de l'environnement de réception utilisateur isolé

Exécuter exclusivement sur une instance dédiée de réception (jamais sur production), avec données synthétiques et comptes de test :

1. **Provisionner l'environnement isolé** : base PostgreSQL 17/18 dédiée (`ergon_uat_reception`, `synchronous_commit=on`), Redis dédié avec mot de passe fort, réseau Docker dédié, `DJANGO_MEDIA_ROOT` privé (`chmod 0700`), `DJANGO_SECRET_KEY` et `TITANSIGN_EVIDENCE_WRAPPING_KEY` synthétiques distincts, `EMAIL_BACKEND=django.core.mail.backends.locmem.EmailBackend`.
2. **Appliquer migrations & privilèges minimaux** :
   ```bash
   python backend/manage.py migrate --noinput
   python backend/manage.py migrate_titansign \
     --schema titansign --create-schema --runtime-role titansign_runtime --apply-grants
   ```
3. **Peupler les données synthétiques (étape dédiée `DJANGO_DEBUG=true` sur base isolée uniquement)** :
   ```bash
   DJANGO_DEBUG=true python backend/manage.py sync_company_role_catalog
   DJANGO_DEBUG=true python backend/manage.py seed_complete_demo
   ```
   Créer les 5 comptes de réception (`uat_gerant` → `owner_manager`, `uat_commercial` → `manager`, `uat_comptable` → `accountant`, `uat_magasinier` → `storekeeper`, `uat_sans_role` → aucun rôle).
4. **Conduire la recette en deux phases strictes (`DJANGO_DEBUG=false`)** :
   - **Phase 1 (`TITANSIGN_ENABLED=false`)** : valider UAT-01, UAT-02, UAT-03, UAT-06, UAT-07, UAT-08, UAT-09, UAT-10, UAT-11, UAT-12 (non-régression ERP complète, `GET /api/v1/signatures/status/` → `503`).
   - **Phase 2 (`TITANSIGN_ENABLED=true`, `TITANSIGN_EMPLOYEE_CAPTURE_ENABLED=true`, `TITANSIGN_PAPER_SCAN_ENABLED=true`, `TITANSIGN_OPERATIONAL_FREEZE_ENABLED=true`)** : valider UAT-04 (signature autonome avec représentant distinct), UAT-05 (scan papier + revue indépendante 4 yeux) et UAT-09-ON (`403` magasinier sur contrats commerciaux).
5. **Clôturer la recette** : faire renseigner et signer le procès-verbal de réception utilisateur par les équipes Ergon (Direction, Commercial, Comptabilité, Logistique) ; les tests automatisés ne remplacent jamais cette acceptation humaine.
