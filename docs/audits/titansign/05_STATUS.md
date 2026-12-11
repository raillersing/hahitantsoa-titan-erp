# 05 — Suivi opérationnel TitanSign

Dernière mise à jour : 2026-12-11. Baseline `main` : `1ef7b9201924d2eec8d9bf11cf8e4ef49c53494e` (`#994` + `#993` ERP-SYNC + `#995` fusionnées) ; `integration/titansign-core` : `40979f5f89629c921742389bf220393c5dd0fda0`. Profil `gemini-native-wsl-titansign-mutating` qualifié (`QUALIFICATION_ACCEPTED`, PR `TEST ONLY` `#997` fermée sans fusion) et activé (`ACTIVE`, `#975` commentaire `7630645045`).

**Phase 4 TitanSign ONE GO (Ergon-first) — 4 PR candidates ouvertes, non fusionnées, CI vertes** :
- Backend Core + TS-019/020 + TS-023 + TS-015/021/022/024/025/029 : [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (`affb9620bc5b4c7250de9c5c6db78879d3c974e2`), [CI `48855111687`](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48855111687) **SUCCESS** (`1607 passed, 2 skipped`, PG 18 + Ruff 110/110 + `manage.py check` + `makemigrations`).
- Frontend Capture (`#979` + cumulatif TS-011/012/016) : [PR #1000](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1000) (`5fa2708dae6436ce7abb162752064181698b892a`), [CI `48853422326`](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48853422326) **SUCCESS** (`102/102` fichiers Vitest, `1073/1073` tests PASS, `vite build` 5,21 s).
- Packages Wacom STU Bridge (`TS-014`) : [PR #999](https://github.com/raillersing/hahitantsoa-titan-erp/pull/999) (`41e598510cab4c686efb975d708b528a06905322`), [CI `48853392537`](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48853392537) **SUCCESS** (+ `83 passed` local Python 3.14 + `cryptography`).
- Documentation & Runbooks (`TS-019/020`, `TS-029`, suivi `05_STATUS.md`) : présente branche `docs/titansign-onego-ergon-status`.
- **Hors périmètre Ergon / maintenus DÉSACTIVÉS** : biométrie expérimentale (`TS-026/027`) et modules SaaS / SDK partenaire public (`TS-028/030/031`). Aucun appel live SMTP/KMS/fournisseur, aucune fusion automatique, aucun déploiement.

États : TODO, IN_PROGRESS, BLOCKED, REVIEW, MERGED_PENDING_MAIN_CI, DONE. DONE exige PR fusionnée, CI main exacte verte et preuves/cleanup selon gouvernance. Une validation externe peut rester BLOCKED alors que les tâches indépendantes avancent.

| Lot | Statut | Preuve / dépendance immédiate |
|---|---|---|
| TS-000 Baseline dynamique | IN_PROGRESS | Audit statique et deux tests PDF réels validés sur main ([run 47079528731](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47079528731)) ; inventaire DB et 9 tests logistiques #950 fusionnés, CI main [47082394458](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47082394458) verte ; audit PostgreSQL #953 et tests DEC-009 #955/#958–961 fusionnés ; audit contradictoire Codex rapporté par responsable, #956 recette exacte restante ; revue et wrappers restants |
| TS-001 PRD et ADR | REVIEW | Plan initial en revue ; ADR définitifs après TS-000 |
| TS-002 Licence et matériel Wacom | BLOCKED | Produit/contrat/matériel client à identifier |
| TS-003 Menaces et conformité | IN_PROGRESS | [Modèle de menaces initial](08_TS003_THREAT_MODEL_DRAFT.md) ; revue technique et juridique à effectuer après TS-000 |
| TS-004 Tenant foundation | REVIEW | Contrat tenant sur `integration/titansign-core` (`40979f5f`) + réconcilié dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) ; fusion & activation soumises à contre-revue ChatGPT + décision humaine |
| TS-005 Document revisions | REVIEW | Révision intégrité + readback PDF 100 Mio (`pdf_limits.py`) réconciliés dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (`TESTÉ RÉELLEMENT` PG 18) |
| TS-006 Politiques et zones | REVIEW | Politiques figées (`#990`, migration `0003`) réconciliées sans `#989` dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (`TESTÉ RÉELLEMENT` PG 18) |
| TS-007 Signature Core | REVIEW | Lifecycle, challenge, consentement, émetteur ERP (`#982/#986`) réconciliés dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (`TESTÉ RÉELLEMENT` PG 18) |
| TS-008 Evidence Vault | REVIEW | Hardening Vault, rétention, gardes append-only (`#984`, migrations `0001–0002`) réconciliés dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (`TESTÉ RÉELLEMENT` PG 18) |
| TS-009 PDF et gel éditeur | REVIEW | Readback PDF immuable + limite configurable 100 Mio (`TS-023 V2`) dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) |
| TS-010 Audit/outbox métier | REVIEW | Outbox PostgreSQL + executor (`#982/#985`) + consommation idempotente `operational_finalization.py` (`UNPROJECTED` explicite sans adapter SYNC) dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) |
| TS-011 Capture web universelle | REVIEW | [PR #1000](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1000) (`#979` + cumulatif capture, `1073/1073` Vitest PASS + build CI `48853422326`) ; biométrie dynamique OFF |
| TS-012 Ink engine | REVIEW | Primitives d’encre & validation dans [PR #1000](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1000) (pression simulée non présentée comme biométrie) |
| TS-013 Wacom STU natif | BLOCKED | Protocole synthétique dans [PR #1000](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1000) ; matériel physique, pilotes, firmware et licences Wacom non fournis |
| TS-014 Device bridge | REVIEW | Gate d’appairage Ed25519 / loopback / anti-rejeu dans [PR #999](https://github.com/raillersing/hahitantsoa-titan-erp/pull/999) (`83/83` pytest PASS, CI `48853392537` PASS) ; matériel physique restant à qualifier |
| TS-015 Wacom commercial | BLOCKED | Intégration synthétique `wacom_commercial_binding.py` (provider OFF par défaut) dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) ; SKU, licence et SDK commerciaux réels requis avant activation |
| TS-016 Recette capture | IN_PROGRESS | Tests unitaires & fixture E2E préparés dans [PR #1000](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1000) ; recette matériel physique Wacom restante |
| TS-017 Contrat Titan | REVIEW | Préconditions scan papier (`#980`) dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) ; interface ERP-SYNC partagée (`references-only/`) à coordonner avec l’agent SYNC sans duplication |
| TS-018 Contrat Hahitantsoa | REVIEW | Préconditions scan papier (`#980`) dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) ; interface ERP-SYNC partagée à coordonner avec l’agent SYNC |
| TS-019 Logistique | REVIEW | `operational_issuance.py` + `operational_revision_store.py` (migration `0004`) + `operational_finalization.py` dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (`211/211` tests TS-019/020 PG 17 PASS, CI PG 18 PASS) ; projection métier ERP-SYNC maintenue `UNPROJECTED` sans écriture hors périmètre |
| TS-020 Autres documents | REVIEW | Couvert avec TS-019 dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) ; bons de sortie internes / commandes fournisseurs et règlement intérieur soumis à arbitrage métier |
| TS-021 Marketplace / Registry | REVIEW | `provider_registry.py` (`#981`) + `provider_capabilities.py` dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (sélection explicite, 0 fallback) |
| TS-022 signotec et DocuSign | REVIEW | `connect_hmac.py` + `connect_reconciliation.py` (mode simulé/isolé uniquement, 0 appel live) dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) ; validation juridique & sandbox live requises |
| TS-023 Trust PDF et Verify | REVIEW | `pdf_limits.py` (100 Mio) + `trust/public_verify.py` + `trust/verification_report.py` dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (évaluation pyHanko/certificats production restante) |
| TS-024 Signature distante | REVIEW | `remote/{invitation,invitation_store,access_gate,notification}.py` (mode sandbox isolé, 0 SMTP live, PG concurrence vérifiée) dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) |
| TS-025 Offline sync | REVIEW | `signatures/sync/{offline_ticket,offline_envelope}.py` (TitanSign offline uniquement, distinct ERP-SYNC) dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) ; anti-rejeu persistant serveur restant |
| TS-026 Biométrie statistique | BLOCKED | **DIFFÉRÉ / DÉSACTIVÉ POUR ERGON** (R&D synthétique hors périmètre actif, G6 & cadre juridique requis) |
| TS-027 IA et comparaison Wacom | BLOCKED | **DIFFÉRÉ / DÉSACTIVÉ POUR ERGON** (biométrie expérimentale interdite d’activation) |
| TS-028 Entitlements et usage SaaS | BLOCKED | **DIFFÉRÉ / DÉSACTIVÉ POUR ERGON** (priorité Ergon-first ; aucun clone SaaS) |
| TS-029 Exploitation et recovery | REVIEW | `operations/recovery_manifest.py` dans [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) + runbook `docs/runbooks/titansign-recovery-candidate.md` ; test de restauration isolée réel & arbitrage RPO/RTO restants |
| TS-030 API/SDK partenaires | BLOCKED | **DIFFÉRÉ / DÉSACTIVÉ POUR ERGON** (API publique différée) |
| TS-031 Pilote et SaaS readiness | BLOCKED | **DIFFÉRÉ / DÉSACTIVÉ POUR ERGON** (priorité Ergon-first) |

G0–G7 : NON VALIDÉS ; preuves partielles de baseline backend/PDF disponibles, pas de recette du moteur TitanSign. La CI du commit de référence est une preuve de baseline GitHub, non une preuve de fonctionnement TitanSign.

## Blockers et décisions attendues
- Client : référence de licence et modèle exact du matériel Wacom, droit d'usage ERP et redistribution ; transmettre uniquement documentation expurgée, pas de clés.
- Juriste/responsable données : finalité, base juridique, CMIL, consentement/alternative, durée, transferts et sous-traitance.
- Orchestrateur : environnement WSL et profils, priorité relative au Lot 8, revue des ADR et plan tenant transversal ; ne pas écraser file officielle.
- R&D : jeux de données autorisés, accès comparateur et protocole indépendant.
- Production : certificats, coffre/KMS, stockage privé, RPO/RTO, recette et audit ; aucun secret dans le dépôt public.

## Journal de livraison
| Date | Action | Preuve | Suite |
|---|---|---|---|
| 2026-12-03 | Inventaire distant + plan docs | SHA et CI ci-dessus ; liens 01_BASELINE | TS-000 dynamique, TS-001 revue |
 
| 2026-12-03 | PR #945 fusionnée et main CI documentaire verte ; audit statique complémentaire et modèle de menaces proposé | 4e624f2e08d2047042e74150b985999352b68114 ; run 47056275496 ; #946 | TS-000 dynamique non exécuté ; TS-003 revue à préparer |

| 2026-12-03 | CI main #947 success ; preuves historiques backend/frontend comparées ; inventaire modèles et stratégie TS-004 | f402798b381af2bd126203e093022886691dd9c7 ; run 47056882134 ; #948 tests PDF en validation | Audit dynamique et gates restent ouverts |

| 2026-12-03 | #948 fusionnée, #949 fusionnée, CI main backend 4/4 verte ; #950 inventaire DB et suite logistique en validation | c187ec0f732637667080dcfd42d0f43614812012 ; run 47079528731 ; #946 | G0 ouvert ; WSL, recette et revue restantes |

| 2026-12-03 | #950 et #951 fusionnées, inventaire PostgreSQL 89 modèles et 90 tables, 9 tests logistiques collectés ; classification TS-004A proposée | c791b069348adb852257a6d055152cfaaf0a4fee ; CI 47082394458 success ; journal #946 | G0 et revue ownership restent ouverts |

| 2026-12-03 | #953/#955/#958/#959/#960/#961 fusionnées ; protections contractuelles et rapprochement | [CI #961](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47178116831) : 655+656+609+626=2546 PASS ; main 9be21d0e4992e15a6f06b9aed6deda47eb418cca, CI 47182339479 success | #957 rouverte : renouvellement, anciens contrats, révision exacte ; #956 recette navigateur exacte restante |
| 2026-12-03 | Préparation code TS-004B sur branche brouillon #962 | 83b01dde65ce540e9df6b95b3aee0684e5f566e7 ; 10 scénarios unitaires écrits, résultats non présumés | G0/ownership/ADR à valider ; aucun branchement, aucune migration |

| 2026-12-03 | Responsable confirme Ergon = unique entreprise actuelle ; Titan et Hahitantsoa = activités ; #962 adapté à la résolution sans sélecteur | 95c6931373977d65ed60a9a5180a4a61b15e3d23 ; 14 scénarios écrits ; CI exacte à confirmer | [Politique V1 proposée](09_TS004_TENANT_MODEL_INVENTORY.md), aucune migration ni attribution automatique, G0 et revues ouverts |

| 2026-12-03 | Responsable confirme finalisation ERP Ergon avant clonage vers SaaS générique location/événementiel ; CI révisée #962 verte | [CI 47186232606](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47186232606), SHA 95c6931373977d65ed60a9a5180a4a61b15e3d23 ; [stratégie](00_MASTER_PLAN.md) | G0 ouvert ; revue ADR pour répartition des lots ; aucun clone ni activation |
| 2026-12-11 | Phase 4 TitanSign ONE GO (profil `gemini-native-wsl-titansign-mutating` `ACTIVE`, `#975` `7630645045`) : 4 PR par scope sans fusion auto | [PR #999](https://github.com/raillersing/hahitantsoa-titan-erp/pull/999) (`41e59851`, CI `48853392537` PASS, 83 pytest) ; [PR #1000](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1000) (`5fa2708d`, CI `48853422326` PASS, 1073 Vitest + build) ; [PR #1001](https://github.com/raillersing/hahitantsoa-titan-erp/pull/1001) (`affb9620`, CI `48855111687` PASS, 1607 passed / 2 skipped `pypdf` optionnel PG 18) | Contre-revue indépendante ChatGPT GPT-6.2 sur `#999/#1000/#1001` + décision humaine de fusion ; G0–G7 restent NON VALIDÉS tant que non fusionnés et non réceptionnés |

Ajouter une ligne après chaque lot/PR. Mettre les preuves à jour au SHA réellement fusionné. Ne jamais cocher un gate sans rapport et approbation. Si un lot est bloqué, indiquer propriétaire de la décision, raison et prochain lot indépendant.
