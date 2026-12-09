# 05 — Suivi opérationnel TitanSign

Contexte historique au 7 décembre 2026. Baseline main inspectée `ee539e1c61ce4ab2a5ab0e005cf2b599d96eee0f`. Aucun lot TitanSign runtime terminé; G0–G7 NON VALIDÉS.

**Chemin critique indiqué le 7 décembre :** terminer revue indépendante et décision humaine #970, puis CI exacte main et qualification documentée. G0 reste ouvert : #956 et #968 non fusionnées; la recette combinée #969 TEST ONLY est une preuve partielle, pas une intégration. Ensuite TS-004/G1, TS-005/006, TS-007/008, TS-009/010/G2 selon les dépendances de 03_BACKLOG. TS-002/003 peuvent avancer indépendamment. Aucun clone SaaS ni activation sensible.

## Reprise G0 — 9 décembre 2026

G0 reste ouvert. TS-000 est en qualification. TS-001 est en attente d’acceptation humaine. La base de consolidation est `integration/titansign-core@40979f5f89629c921742389bf220393c5dd0fda0` ([CI exacte](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47763086475)). Les entrées du 7 décembre ci-dessous restent historiques.

| Preuve | SHA exécuté | Résultat et portée |
|---|---|---|
| [Recette combinée #969](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47764290494) | `37d9eeb7108eedd82c0ed611e5d6e9f0e4f2b412` | 9 jobs réussis, dont navigateur. Le journal montre séparément Titan et Hahitantsoa, contrat avant versement. TEST ONLY. |
| [Recette demandée pour #956](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48279033137) | `7b88ded220a8ac799c8cf319fab7e39aabd73540` | Déclenchement officiel code 0. Job navigateur code 1 : `auth-session.spec.ts` (1 réussi, 2 échoués), ambiguïté de `getByLabel('Mot de passe')`. Le groupe DEC-009 n’a pas été exécuté. Les 8 autres jobs, dont le contrôle de politique, ont réussi. |
| [#968](https://github.com/raillersing/hahitantsoa-titan-erp/pull/968) | `ca3dd1e84aef1284bc9a06e3ad4daa43429d7785` | HEAD confirmé. La preuve #969 qualifie son arbre combiné, indépendamment du rollup de #968. |
| [Socle candidat #982](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48246474907) | `fcc92d58f27b501849e30fdb0d0f6c04666fe3f2` | 598 tests ciblés réussis sur ce SHA. Les preuves d’activation et de restauration restent à établir. |

Le blob `frontend/e2e/lifecycle-write-titan.spec.ts` est identique entre #969 et le HEAD de #956. Les arbres frontend diffèrent. Conserver les résultats par SHA. Le candidat combiné utilise `exact: true` pour les deux sélecteurs concernés. Le diff de ce seul fichier passe `git apply --check` sur #956, sans application. Porter ce correctif dans le périmètre frontend propriétaire, puis relancer la recette sur le nouveau SHA. Le déclenchement est journalisé via `erp-logged-run titansign-g0-dispatch`. Le HEAD est vérifié avec `git ls-remote`, les jobs avec `gh run view --json headSha,conclusion,jobs` et les scénarios effectivement exécutés avec le journal du job navigateur.

### Candidats de recette isolés

- [Run 48279860219](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48279860219), SHA `fd3daf7823345056788209cda6577cfbb9ea1dcf`, branche `test/titansign-g0-dec009`. Les deux sélecteurs de mot de passe d’`auth-session.spec.ts` sont repris à l’identique de #969. Le groupe authentification passe 3/3. Le job s’arrête au groupe `phase1f-real-backend.spec.ts`, 8 réussis et 3 échecs sur la même collision de libellé.
- [Run 48280421734](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48280421734), SHA `523101e47abd65fbea141ee6ee323f6b306263d8`. Portage des deux derniers fichiers de recette de #969, sans modification du code produit ou du workflow. Les trois groupes de préflight passent (3 + 11 + 1). Les deux scénarios du cycle commercial sont bloqués à la connexion, avant toute assertion DEC-009. Le job navigateur échoue.
- Le workflow de #956 initialise uniquement le compte de développement standard. Le scénario DEC-009 attend deux comptes synthétiques dédiés. #969 les initialise dans le job navigateur. Cette différence de configuration de recette doit être vérifiée indépendamment des sélecteurs.

- Recette locale Chromium sur le même SHA `523101e47abd65fbea141ee6ee323f6b306263d8`, Django/PostgreSQL et Redis isolés, Vite preview, deux comptes synthétiques provisionnés, Playwright `e2e/lifecycle-write-titan.spec.ts`. Build code 0. Playwright code 1, 0/2 scénarios complets. Titan : signature 200 puis versement 200, assertion finale de comptabilisation échouée (0 ligne, 1 attendue). Hahitantsoa : signature 200 puis versement 200, assertion d’indisponibilité de l’aperçu facture échouée après acompte. Les journaux HTTP confirment l’ordre signature → versement sur les deux volets. L’arbre #956 seul ne contient pas `backend/apps/billing/final_invoice.py`, présent dans le candidat combiné. Requalifier un candidat intégrant les dépendances #968 et les fixtures de recette. Préserver toutes les assertions. Commande et diagnostics locaux : `erp-logged-run titansign-g0-local-dec009`.

### Consolidation du socle

Comparaisons GitHub REST `compare/40979f5...<SHA>` réussies. Pour une branche divergente, les fichiers listés sont ceux depuis l’ancêtre commun et nécessitent une comparaison de contenu avant tout portage.

| PR | HEAD | Avance / retard sur intégration | Suite |
|---|---|---|---|
| #962 | `95c6931373977d65ed60a9a5180a4a61b15e3d23` | 2 / 25 | Contexte tenant et fichier de tests identiques par comparaison des deux arbres. |
| #964 | `5f6665b0f3f4172946cfe54290333b1dcc6a3308` | 3 / 25 | Module de révision documentaire et fichier de tests identiques. |
| #965 | `e678f243c98897609579c665a46baa2077a7be28` | 2 / 21 | Modules de zones et politiques et leurs deux fichiers de tests identiques. |
| #966 | `1c0066d81ae06d1b43b516046e8a6608cf139be5` | 29 / 21 | Écarts Vault : modification de `evidence_guards.py`, ajout de `evidence_recovery.py` et `evidence_retention.py` dans #966. Préserver les travaux du Vault et éviter un portage global. |
| #982 | `fcc92d58f27b501849e30fdb0d0f6c04666fe3f2` | 45 / 0 | Examiner émission demande/session, politique figée, autorisation et capture employé, finalisation et lecture du document final, migrations 0001/0002 et outbox PostgreSQL ensemble. Vérifier atomicité preuve–finalisation–événement, rollback, concurrence, idempotence, privilèges applicatifs et raccord des routes. |

Comparaison directe des arbres par `git diff --name-status` et inspection transactionnelle par `git grep` au SHA de #982, code 0 (`erp-logged-run titansign-g0-core-compare`). Le candidat verrouille demande et session par `select_for_update` dans les transactions de capture et d’émission. La finalisation exige PostgreSQL et une transaction active, puis prépare l’événement avec `stage_outbox_candidate`. La migration 0002 définit des triggers de protection du Vault, de l’audit et de l’outbox. Aucun montage `apps.signatures` trouvé sous `backend/config` à ce SHA. Le candidat dispose de tests avec rôles PostgreSQL `NOSUPERUSER` et `SET ROLE`, notamment pour capture, finalisation et contention. La suite ciblée en CI utilise PostgreSQL 18. Sur une archive Git du SHA exact, Ruff format check (61 fichiers) et Ruff check réussissent, code 0 (`erp-logged-run titansign-982-ruff-exact`). Ces tests ne qualifient pas les grants d’un déploiement Ergon. Revue indépendante : `employee_capture_http.py` est non monté, la migration 0002 est explicitement irréversible, la politique figée exige adoption par l’émetteur sans réinterpréter les anciens digests opaques, et l’outbox utilise `FOR UPDATE SKIP LOCKED` pour la projection en base. Worker planifié, publication externe et reprise restent à qualifier.

### TS-001 — Décisions à soumettre

Ergon reste l’unique entreprise du produit actuel, avec Titan et Hahitantsoa comme activités distinctes. Le futur SaaS commercial est un produit dérivé. Ses besoins d’isolation et de distribution ne justifient pas un second tenant réel dans Ergon. Préserver les quatre modes : manuscrite native, Wacom, fournisseur externe et import de document signé sur papier. Le papier apporte une preuve et une revue humaine associées à la révision exacte. DEC-009 et SYNC imposent de conserver l’historique documentaire, d’empêcher le réemploi d’une preuve sur un autre document et de garder contrat signé et versement avant confirmation selon les règles métier.

À accepter humainement : clôture G0 et ADR résiduels, affectation d’un réviseur distinct habilité et périmètre du pilote. Licence, modèle, OS et SDK Wacom ainsi que base juridique, alternatives, conservation et autorisation de données biométriques conditionnent les travaux concernés. Ces décisions ne sont pas réputées acquises. Aucun portage de code ni activation avant les gates applicables. #971 et #977 restent TEST ONLY.

### Résolution et qualification du 9 décembre

- TS-000. Le candidat de qualification `00deb31334199db40ff3ceccb3a1afe090536a3d` sur `test/titansign-g0-combined` assemble #956 `7b88ded2`, #968 `ca3dd1e8` et les fixtures #973 `7aa8deea1`. Les sélecteurs de recette de `523101e` sont conservés. Le seul conflit, `frontend/src/types.ts`, reprend la résolution déjà vérifiée. L’arbre est strictement identique à celui de #969, dont la branche ne figure pas dans les parents du candidat. #983 `2bd40c28` a évolué sur la facturation et nécessite une qualification séparée. [CI exacte](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48282723108).
- Premier essai navigateur. Les groupes de préflight passent (3 + 11 + 1) et Titan passe, y compris la facture comptable unique et la conservation du paiement. Hahitantsoa reste à l’aperçu proforma après le clic vers les conditions financières. L’aperçu répond 200, aucune requête d’émission du proforma n’apparaît avant l’échec. La cause de cette transition reste à établir. Les assertions restent identiques. La relance des jobs échoués passe sur le même SHA : 9 jobs réussis au cumul et 17 tests navigateur réussis (3 + 11 + 1 + 2), dont les deux cycles commerciaux. La première panne n’a pas été reproduite lors de la relance.
- TS-001 et TS-002. [Fiches d’arbitrage, contrat de montage runtime et matrice Wacom](11_G0_DECISIONS_RUNTIME_WACOM.md). Les décisions acceptées sont préservées. L’acceptation fonctionnelle, la qualification juridique et la revue GitHub restent distinctes. Revue indépendante des deux documents sans blocage. #972 reste en revue et conserve sa branche propriétaire.
- TS-008. Le portage ciblé de #966 sur #982 est publié sur `test/titansign-vault-isolated@73026142cf70d162c1d1c232480310a2a627404a`. Il ajoute l’attestation des gardes PostgreSQL, le diagnostic structurel de récupération paginé et la décision de rétention conservatrice, avec tests associés. Ruff, format, garde de périmètre et diff réussissent. PostgreSQL 17.10 isolé, 24 tests réussis sans saut, dont la contention réelle (`erp-logged-run titansign-vault-pg-role`, code 0). Revue indépendante sans constat bloquant sur les trois briques. Aucun montage Django, mutation de schéma, purge ou mécanisme de réparation automatique. CI du portage non exécutée.
- G0 reste ouvert. Le candidat de recette n’est pas une livraison à fusionner. La qualification du candidat intégrable avec le chemin de livraison retenu et l’acceptation humaine de TS-001 restent requises.

### Qualification complémentaire

- Vault `1247d787d3ce4ef6478fe6560315aaf6d5b64f58`. PostgreSQL 17.10 isolé, 24 tests ciblés réussis. Trois nouveaux cas dans le test de contention vérifient que l’attestation refuse un trigger d’audit absent, désactivé ou réservé à la réplication, puis accepte sa définition d’origine après rollback. Revue indépendante favorable, Ruff et garde de périmètre réussis. Journal `titansign-vault-negative-pg`. Aucun changement de schéma livré.
- Le rapprochement en lecture seule de la qualification DEC-009 avec #983 `2bd40c28` révèle quatre conflits : `backend/apps/billing/final_invoice.py`, `backend/apps/billing/services.py`, `backend/apps/documents/services.py` et `backend/apps/hahitantsoa/views.py`. Journal `titansign-g0-sync-overlap` (code 1, conflits Git attendus). Coordonner le rapprochement avec les propriétaires de facturation et de SYNC, puis rejouer les deux cycles sur le SHA résultant.
- Les PR #956, #968, #972, #973, #982 et #983 restent ouvertes avec revue requise. La qualification de la combinaison #956/#968/#973 aide la revue, mais ne résout pas les conflits SYNC et ne vaut pas intégration. G0 reste ouvert.

### Consolidation runtime et préparation du rapprochement

- Le candidat Vault local `ae594a1bd5904020d94d784c1b19c747f65ab262` ajoute une qualification PostgreSQL de la mise à niveau 0001 → 0002. Un conflit synthétique en fin de migration provoque le rollback de l’index et de l’outbox. La demande et son digest restent lisibles. Une nouvelle exécution réussit après retrait du conflit, les gardes sont attestés et le plan de migration devient vide. PostgreSQL 17.10, 2 tests ciblés réussis, dont la contention et les refus du rôle applicatif. Revue indépendante favorable. Journal `titansign-vault-upgrade-matrix`. Aucun changement de migration ni montage ERP.
- #982 calcule déjà le digest dans `issue_signature_request`. `issue_native_session` verrouille la demande, contrôle le document et la révision, puis recalcule et compare le digest. Les tests existants couvrent la substitution et le rollback. Le portage restant concerne le raccordement d’un émetteur ERP autorisé, la résolution serveur de la politique et les routes derrière les gates de montage.
- Rapprochement DEC-009/SYNC à réserver entre propriétaires. Dans `post_final_invoice`, conserver l’ordre de verrouillage dossier → document de SYNC et le refus d’une révision obsolète en plus de la projection unique. Réconcilier `compute_hahitantsoa_financial_closeout_summary` avec les montants applicables à la révision. Relier la création documentaire et la génération PDF à la révision applicable tout en conservant les gardes métier et historiques. Vérifier que la vue Hahitantsoa passe par ces services sans chemin de contournement. Le SHA combiné avec SYNC reste à constituer.
- Outbox. Le store assure déjà verrouillage concurrent, retry borné et acquittement atomique d’une projection en base. La preuve d’une publication externe avec reprise après crash exige le choix du transport et du contrat de déduplication du consommateur. Maintenir la projection ERP derrière la vérification serveur de l’artefact exact. Aucun worker activé.

### Sprint de livraison Vault et aperçu DEC-009/SYNC

- Vault. Les trois commits de qualification ont été portés sans fusion de la branche TEST ONLY sur `feat/titansign-vault-hardening@1e851b9c6abaf430be1ef401f7c182f1f4f27802`. Le diff contre le candidat de qualification est vide. [PR #984](https://github.com/raillersing/hahitantsoa-titan-erp/pull/984) en brouillon, dépendante de #982. [Validation canonique](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48294876743) réussie, 599 tests PostgreSQL 18.7. Le checkout de CI `04a13a68a0ac26bef9886c2deaae88717f1933c1` a le même arbre que le HEAD de livraison.
- DEC-009/SYNC. Aperçu non publié `817a3334ad62a0b445d6a688a11e3f11bf202c64` construit sans branche propriétaire. Le rapprochement conserve la clôture financière commune, les verrous dossier → document, les gardes de révision et le lien de la vue Hahitantsoa à l’application effective. Un double appel à `post_final_invoice` introduit par l’assemblage automatique a été retiré. Le patch local vérifié est destiné à la revue après attribution du périmètre, puis à une recette sur candidat publié. Sur cet aperçu, 54 tests backend réussissent sous PostgreSQL 17.10, dont les suites d’avenants, de clôture et de rapprochement facture (journal `presync-dec009-sync-deduplicated-tests`, code 0). Aucun navigateur exécuté sur cet arbre.
- [Orientations de consolidation](11_G0_DECISIONS_RUNTIME_WACOM.md) mises à jour. Le montage produit, l’émetteur et le transport Outbox restent à intégrer. G0 reste ouvert.

### Émetteur et exécuteur Outbox isolés

- ERP. Les HEAD #956, #968 et #983 n’ont pas changé. Le patch reconstruit exactement l’arbre provisoire `817a3334ad62a0b445d6a688a11e3f11bf202c64` dans un index temporaire. Attribution inter-agents et recette navigateur publiée en attente.
- [#986](https://github.com/raillersing/hahitantsoa-titan-erp/pull/986) `3bafc3175f1e8552569e6f3ecf90143abb9c713b` ajoute la composition serveur de l’émission et le contrat de stockage du snapshot dans la transaction. L’adaptateur contrôle la cible exacte, résout la politique par entreprise et activité, et préserve les modes par rôle. Sept tests réussis localement sur PostgreSQL 17.10, dont rollback de la demande et des participants sur erreur du stockage synthétique. Le résolveur ERP, les permissions métier et le stockage durable restent à brancher. [CI ciblée](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48301045064), 604 tests réussis sur PostgreSQL 18.7.
- [#985](https://github.com/raillersing/hahitantsoa-titan-erp/pull/985) `50852431147eceb37a5dc73721d8340a620282fa` ajoute l’exécuteur borné via le consommateur vérifié. Arrêt entre événements, une transaction par événement et compteurs seuls. 35 tests ciblés réussis sur PostgreSQL 17.10, dont projection sous rôle restreint et reprise sans seconde projection. Le démarrage du processus et la projection métier réelle restent à brancher. [CI ciblée](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/48300852437), 602 tests réussis sur PostgreSQL 18.7. Les deux PR sont en brouillon, empilées sur #982.
- Vault #984. Identité de l’arbre CI et HEAD revérifiée (`e1ddcb7652f074b781d637bab010dead5670ef1d`, code 0). #982 et #984 restent en revue. G0 et le montage ERP restent ouverts.

## Réconciliation au 7 décembre — preuves exactes
- [#970](https://github.com/raillersing/hahitantsoa-titan-erp/pull/970) head `8d367fcc4f9dcdd1466fd2bd99709202b1b3c198`: gouvernance proposée, prête pour revue, [CI 47796939013](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47796939013) success. Demande de revue Copilot tentée via GitHub; aucun réviseur ni résultat observable à ce stade. Ne pas assimiler à une revue indépendante approuvée.
- [#971](https://github.com/raillersing/hahitantsoa-titan-erp/pull/971) TEST ONLY — NE PAS FUSIONNER. Base intégration `40979f5f89629c921742389bf220393c5dd0fda0`, head `f18acabb5388c2a82b985c60ec46eca2fb523f4d`. [CI 47797715641](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47797715641) success; checkout merge PR 6fc677b, PostgreSQL 18.7, 46 fichiers formatés, lint OK, Django check OK, aucune dérive migrations, 516 tests réussis en 28,23 s. 478 baseline synchronisée + 38 régressions (14 tenant, 6 intégrité, 13 policy, 5 UTC). Le commit précédent a échoué au formatage Python 3.14, corrigé ensuite. Preuve de recette ciblée, non équivalente à une validation des migrations ou de l'activation produit.
- [#956](https://github.com/raillersing/hahitantsoa-titan-erp/pull/956) `bb260fd096216ae699c6ec5466ca172e3ca9591e`: [CI 47543579951](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47543579951) success, navigateur ignoré. [#969](https://github.com/raillersing/hahitantsoa-titan-erp/pull/969) TEST ONLY `37d9eeb7108eedd82c0ed611e5d6e9f0e4f2b412` [CI 47764290494](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47764290494) 9/9 jobs, navigateur 3+11+1+2 = 17 tests réussis. #968 ouverte head `ca3dd1e84aef1284bc9a06e3ad4daa43429d7785`; #957 ouverte. Ne pas fusionner #969; reporter les corrections approuvées dans les PR propriétaires, revalider leurs SHA et main.
- Les 4 PR de livraison originales restent inchangées: #962 95c69313, #964 5f6665b0, #965 e678f243, #966 1c0066d8. Ne pas refaire les 36 fichiers initialement identiques. Les cinq fichiers repris de #966 et les quatre corrections de #971 sont des candidats à transférer par le propriétaire des branches, après gates. Transférer les régressions avec leur source exacte, pas le commit combiné de recette entier.
- TS-009 et TS-010 : candidats locaux non publiés; archive consolidée du 7 décembre, 29 tests ressources PDF + 27 gel + 17 événement = 73 tests isolés; WeasyPrint 68 vs version projet 63, pas de preuve ORM/PostgreSQL pour ces modules. Pas de sandbox complet, gel persistant, outbox durable ni projection métier. Ne pas refaire ces modules; qualifier leur intégration après les prérequis.

États : TODO, IN_PROGRESS, BLOCKED, REVIEW, MERGED_PENDING_MAIN_CI, DONE. DONE exige PR fusionnée, CI main exacte verte et preuves/cleanup selon gouvernance. Une validation externe peut rester BLOCKED alors que les tâches indépendantes avancent.

| Lot | Statut | Preuve / dépendance immédiate |
|---|---|---|
| TS-000 Baseline dynamique | IN_PROGRESS | Audit statique et deux tests PDF réels validés sur main ([run 47079528731](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47079528731)) ; inventaire DB et 9 tests logistiques #950 fusionnés, CI main [47082394458](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47082394458) verte ; audit PostgreSQL #953 et tests DEC-009 #955/#958–961 fusionnés ; audit contradictoire Codex rapporté par responsable, #956 recette exacte restante ; revue et wrappers restants |
| TS-001 PRD et ADR | REVIEW | Plan initial en revue ; ADR définitifs après TS-000 |
| TS-002 Licence et matériel Wacom | BLOCKED | Produit/contrat/matériel client à identifier |
| TS-003 Menaces et conformité | IN_PROGRESS | [Modèle de menaces initial](08_TS003_THREAT_MODEL_DRAFT.md) ; revue technique et juridique à effectuer après TS-000 |
| TS-004 Tenant foundation | IN_PROGRESS | [TS-004A classification proposée du schéma réel](10_TS004A_SCHEMA_OWNERSHIP.md) ;  [Inventaire et stratégie préparatoire](09_TS004_TENANT_MODEL_INVENTORY.md) ; brouillon #962 (contrat de contexte isolé, sans modèle ni migration) ; intégration après G0 et revue |
| TS-005 Document revisions | IN_PROGRESS | #964 brouillon, primitives SHA-256; corrections #971 testées; modèle, stockage immuable et verrouillage manquants; dépend 004 |
| TS-006 Politiques et zones | IN_PROGRESS | #965 brouillon, règles pures; corrections #971 testées; politique persistante et intégration après 005/001 |
| TS-007 Signature Core | IN_PROGRESS | #966 brouillon empilé, cycle/participants/challenge/transactions candidats; dépend 005/006, aucune activation |
| TS-008 Evidence Vault | IN_PROGRESS | #966 brouillon, coffre/attestation/rétention/recovery candidats; recette #971 verte; autorisations, KMS, restauration et revue légale restent; dépend 007/003 |
| TS-009 PDF et gel éditeur | IN_PROGRESS | préparation locale seulement: ressources PDF et gel; intégration bloquée par 005/007 |
| TS-010 Audit/outbox métier | IN_PROGRESS | préparation locale seulement: contrat d'événement/déduplication; persistance atomique/retry/projections après 007/008/009 |
| TS-011 Capture web universelle | TODO | 007,008,009 |
| TS-012 Ink engine | TODO | 011 |
| TS-013 Wacom STU natif | TODO | 012,002 (droits SDK/matériel),003 (données réelles) |
| TS-014 Device bridge | TODO | 013 (prototype) |
| TS-015 Wacom commercial | TODO | 007,008,009,002,003 |
| TS-016 Recette capture | TODO | 012,013,014,015 |
| TS-017 Contrat Titan | TODO | 010,011 |
| TS-018 Contrat Hahitantsoa | TODO | 010,011 |
| TS-019 Logistique | TODO | 010,011 |
| TS-020 Autres documents | TODO | 017,018,019,006 |
| TS-021 Marketplace | TODO | 007,015,004 |
| TS-022 signotec et DocuSign | TODO | 021,003 (juridique) |
| TS-023 Trust PDF et Verify | TODO | 008,009,010 |
| TS-024 Signature distante | TODO | 010,011,023 |
| TS-025 Offline sync | TODO | 010,012,023 |
| TS-026 Biométrie statistique | TODO | 003,012 |
| TS-027 IA et comparaison Wacom | TODO | 026,016 (pour comparaison),003 |
| TS-028 Entitlements et usage SaaS | TODO | 004,021,010 |
| TS-029 Exploitation et recovery | TODO | 004,008,010 |
| TS-030 API/SDK partenaires | TODO | 023,024,028,029 |
| TS-031 Pilote et SaaS readiness | TODO | 016,020,021,023,028,029 (+022/024/025 si proposés; 027 si biométrie active; 030 si API publique) |

G0–G7 : NON VALIDÉS ; recette ciblée TitanSign #971 disponible, sans intégration runtime. La CI du commit de référence est une preuve de baseline GitHub, non une preuve d'activation TitanSign.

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

| 2026-12-07 | Recette consolidée #971; profil distant #970 en revue | 516 PASS, [CI 47797715641](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47797715641) ; [CI gouvernance 47796939013](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47796939013) | Qualification non acquise, G0/G1 ouverts; conserver les PR sources |

Ajouter une ligne après chaque lot/PR. Mettre les preuves à jour au SHA réellement fusionné. Ne jamais cocher un gate sans rapport et approbation. Si un lot est bloqué, indiquer propriétaire de la décision, raison et prochain lot indépendant.
