# TS-000 — Complément de baseline et protocole de recette

## État vérifié le 3 décembre 2026

- PR [#945](https://github.com/raillersing/hahitantsoa-titan-erp/pull/945) fusionnée à la demande explicite du responsable ; commit main `4e624f2e08d2047042e74150b985999352b68114`.
- [CI exacte main 47056275496](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47056275496) : success. Classify changes et CI policy gate success ; backend, frontend, tooling et browser acceptance skipped (documentation seule).
- [Issue #946](https://github.com/raillersing/hahitantsoa-titan-erp/issues/946) : audit TS-000 encore ouvert.
- Tentative de lecture distante Git par `git ls-remote` sans identifiants : résolution DNS GitHub indisponible dans le conteneur de cette session. Aucun clone, environnement WSL, worktree utilisateur ni Docker vérifiés. Ne pas confondre CI documentaire et recette applicative.
- Le workflow CI prévoit workflow_dispatch, mais le déclenchement manuel n'est pas exposé dans le connecteur utilisé ici. Ne pas modifier la CI ni créer de changements runtime artificiels pour forcer les tests.

## Matrice de cartographie initiale
Références ci-dessous au commit main indiqué ; les résultats sont statiques. Compléter les permissions objet, mutations indirectes, modèles et tests dans TS-000 dynamique. Préserver le Lot 8 existant et les règles A/B.

| Surface | Permission/contrôle existant | Service / modèle | Test à compléter |
|---|---|---|---|
| Documents : génération HTML/PDF, création instance | IsAuthenticated / HasReservationSensitiveAccess selon action | documents/views.py, runtime.py, services.py, DocumentInstance | Cycle réel PDF, droits, checksum, concurrence |
| Documents : override | HasReservationSensitiveAccess ; deux templates de préparation autorisés | override_document_instance_content / DocumentInstance | Préparation editable, gel refuse mutation, révision historique |
| Documents : artefact/PDF | HasPrivateDocumentAccess + contrôle du type via capabilities | is_document_instance_accessible_by_actor ; stockage privé | Scope objet et tenant, empreinte octets, accès historique |
| Documents : templates/version/activation | IsAuthenticated en lecture, permission sensible pour mutations à confirmer pour chaque action | DocumentTemplate/DocumentTemplateVersion | Activation sans effet rétroactif |
| Documents : conversion/void | HasReservationSensitiveAccess | prepare_contract_from_proforma / void_proforma | Original préservé et demande annulée explicitement |
| Titan : contract-signed | HasReservationSensitiveAccess + service métier | mark_reservation_draft_contract_signed / ReservationDraft | Papier vs preuve électronique, confirmation et acompte |
| Hahitantsoa : contract-signed | Contrôle service et route à compléter | mark_hahitantsoa_event_draft_contract_signed / HahitantsoaEventDraft | Même invariants sans mélange de domaines |
| Logistique : signature + complétion passation | Contrôle acteur logistique, état handover/completed | update_logistics_event_signature et service complétion / LogisticsEvent | RECEIVED vs EXCEPTION, opérateur/signataire, cohérence des deux voies |
| Avenants | Contrôles métier/transaction à inventorier | reservations/amendments.py ; Hahitantsoa amendment requests | Avenant n'écrase jamais original |
| Pièces jointes | HasReservationSensitiveAccess | UploadedAttachment, hash, accès privé | Isoler fichiers ; aucun upload assimilé à preuve vérifiée |
| Audit | Rôles/capacités à inspecter | AuditEvent, services | Historique append-only, tenant, logs sans preuves brutes |

Sources : [routes documents](https://github.com/raillersing/hahitantsoa-titan-erp/blob/4e624f2e08d2047042e74150b985999352b68114/backend/apps/documents/urls.py), [services documents](https://github.com/raillersing/hahitantsoa-titan-erp/blob/4e624f2e08d2047042e74150b985999352b68114/backend/apps/documents/services.py), [vues documents](https://github.com/raillersing/hahitantsoa-titan-erp/blob/4e624f2e08d2047042e74150b985999352b68114/backend/apps/documents/views.py), [Titan](https://github.com/raillersing/hahitantsoa-titan-erp/blob/4e624f2e08d2047042e74150b985999352b68114/backend/apps/reservations/confirmation.py), [Hahitantsoa](https://github.com/raillersing/hahitantsoa-titan-erp/blob/4e624f2e08d2047042e74150b985999352b68114/backend/apps/hahitantsoa/services.py), [logistique](https://github.com/raillersing/hahitantsoa-titan-erp/blob/4e624f2e08d2047042e74150b985999352b68114/backend/apps/logistics/services.py). Détail complémentaire : #946. Aucun test de vulnérabilité exécuté.

## Préparation du chantier isolation
Inventaire initial de 20 domaines applicatifs recensés dans l'arborescence avant fusion : audit, billing, blacklist, cashbox, common, customers, documents, excel_import, finance, hahitantsoa, hr_payroll, identity, inventory, logistics, material_package, notifications, payments, procurement, reservations, visits. Ne pas confondre `business_scope` Titan/Hahitantsoa et tenant SaaS. Les modules scope inspectés (reservations, inventory, hahitantsoa) traitent des catégories métier ; les modèles abstraits common ne portent pas à eux seuls un tenant. Vérifier les modèles et relations de chaque domaine (y compris modèles hérités, global tables, numérotation, exports, admin et jobs). Liste de travail, pas preuve d'absence totale d'isolation. Aucune migration avant G0 et revue TS-004.

## Dépendances déclarées (pas versions installées)
[pyproject.toml](https://github.com/raillersing/hahitantsoa-titan-erp/blob/4e624f2e08d2047042e74150b985999352b68114/pyproject.toml) : Python >=3.14,<3.15 ; Django >=5.2.8,<5.3 ; DRF >=3.17,<3.18 ; psycopg[binary] >=3.2,<4 ; WeasyPrint >=63,<64 ; pytest >=9,<10 ; pytest-django >=4.11,<5 ; Ruff >=0.15,<0.16. Relever versions réellement installées et licences/transitives dans l'environnement de test ; vérifier compatibilité de pyHanko/crypto/biométrie avec Python 3.14 et licences de distribution. Ne pas changer les dépendances dans ce lot.

## Protocole de reprise (agent Codex, profil WSL autorisé)
Se référer à AGENTS.md, task-prompt-template, runbook et wrappers existants. Le superviseur désigne worktree propre ; aucun chemin local inventé. Première commande intégrée, depuis worktree autorisé :

```sh
scripts/dev/erp-logged-run ts-000-task-start <<'EOF'
bash scripts/dev/erp-agent-task-start
EOF
```

Après résultat conforme : exécuter les quality gates selon le runbook au HEAD réel (backend quality complet via profil de test officiel, migration check, frontend quality et browser acceptance). Ne pas lire .env, pas de reset, stash, suppression de volume, accès prod, ni copie de données réelles. Enregistrer SHA, commande, exit code, duration, environnement et preuve anonymisée ; arrêter les étapes dépendantes sur échec inexpliqué. Exécuter tests ciblés documents/runtime, logistique/signature, contrats, permissions, avenants ; utiliser génération PDF réelle et données synthétiques dans environnement isolé. Lister les tests collectés avant de conclure à leur couverture.

| Validation | Statut initial | Preuve attendue |
|---|---|---|
| Baseline GitHub main | PASS documentaire | run 47056275496 |
| Worktree et task-start | NOT_RUN | logs wrapper |
| Backend complet + migrations | NOT_RUN | sortie du gate |
| Frontend build et tests | NOT_RUN | sortie du gate |
| Browser acceptance réel | NOT_RUN | rapport Playwright |
| PDF réel et stockage | NOT_RUN | rapport avec hash synthétique |
| Cartographie complète | PARTIAL | matrice enrichie |
| Revue indépendante | PENDING | verdict et écarts |

G0 non validé ; TS-000 reste IN_PROGRESS. Ne pas engager une migration métier tant que baseline et ADR ne sont pas validés. Les préparations TS-002/003 sans données réelles restent indépendantes.
