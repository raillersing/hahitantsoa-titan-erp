# 03 — Backlog exécutable TS-000 à TS-031

32 lots ; statuts dans [05_STATUS](05_STATUS.md). Chaque lot est un objectif de livraison, subdivisé en PR indépendantes selon scopes AGENTS.md. Les dépendances sont des gates de travail, pas un ordre strict par numéro. P0 = bloquant du périmètre applicable. Les champs de modèle/API sont proposés et doivent être figés par ADR. Ne jamais utiliser un statut de test non exécuté comme PASS.

## Contrat commun de chaque lot

Avant : profil explicite, worktree et scope autorisés, task-start via wrapper, HEAD/PR/CI, vérifier règles A/B, risques et dépendances ; une branche/PR contrôlée. Implémenter une tranche cohérente, migration expand/backfill/validate/contract si nécessaire ; aucune migration destructive ni contournement de la freeze. Revue indépendante pour sécurité, modèle, API, droits, métier ; T5 humain obligatoire. Tests ciblés + gates officiels. Après : preuve avec commandes et exit codes, PR/commit SHA, CI exacte PR puis main après fusion humaine, cleanup via runbook, état et prochain lot. Les paths sont des périmètres candidats, pas des permissions implicites : orchestrateur définit allowlist exacte par sous-PR. Tous les rollbacks doivent préserver les preuves historiques.

## TS-000 — Baseline dynamique

- **Priorité :** P0. **Dépendances :** —.
- **Périmètre candidat :** docs/audits/titansign; lecture dépôt entier.
- **Travaux :** Inventaire mutations, routes, tenant, permissions, dépendances et CI; exécuter wrappers et tests de référence; documenter divergences et écarts.
- **Critères d'acceptation / tests :** Rapport reproductible et résultats exact SHA; liste des écarts avec priorité et preuve.
- **Retour arrière :** Aucun changement runtime; revert doc uniquement.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-001 — PRD et ADR

- **Priorité :** P0. **Dépendances :** 000.
- **Périmètre candidat :** docs/audits/titansign.
- **Travaux :** Figer décisions, modèle de menace, frontières, data/API et politique métier A/B; organiser sous-PR backend/frontend.
- **Critères d'acceptation / tests :** Validation humaine des ADR et des politiques, aucun conflit avec AGENTS/A/B.
- **Retour arrière :** Revert doc; décision versionnée.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-002 — Licence et matériel Wacom

- **Priorité :** P0. **Dépendances :** 000 (collecte indépendante possible).
- **Périmètre candidat :** docs/audits/titansign; sandbox séparée.
- **Travaux :** Identifier SKU, SDK/version, matériel/OS, contrat BYOL, redistribution, limites, accès évaluation. Ne pas enregistrer secrets.
- **Critères d'acceptation / tests :** Fiche expurgée + droits confirmés par fournisseur + plan matériel; si inconnu BLOCKED Connect.
- **Retour arrière :** Aucune activation; révoquer accès de test selon propriétaire.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-003 — Menaces et conformité

- **Priorité :** P0. **Dépendances :** 000.
- **Périmètre candidat :** docs/audits/titansign.
- **Travaux :** Cartographier données, risque, base juridique, CMIL, transfert, rétention, droits, incidents, contrôles, modes non biométriques.
- **Critères d'acceptation / tests :** Revue juridique/sécurité tracée; biométrie désactivée tant que validation absente.
- **Retour arrière :** Maintenir flags OFF; aucune donnée réelle.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-004 — Tenant foundation

- **Priorité :** P0. **Dépendances :** 001,003 (conception).
- **Périmètre candidat :** backend/apps/identity, common et domaines cartographiés; migrations par slices.
- **Travaux :** Tenant/membership, rôle app, scoped queries, contraintes DB, stockage/cache/jobs, migration expand/backfill/validate/contract; plan reprise.
- **Critères d'acceptation / tests :** Tests inter-tenant, rôle sans BYPASSRLS, migrations sur copie synthétique, isolation tous domaines; G1.
- **Retour arrière :** Flags, restauration testée; pas de reverse destructive après écritures.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-005 — Document revisions

- **Priorité :** P0. **Dépendances :** 004.
- **Périmètre candidat :** backend/apps/documents; tests.
- **Travaux :** Ajouter révision immuable, hash du PDF réel, stockage append-only, verrouillage instance, migration historique sans fausse preuve.
- **Critères d'acceptation / tests :** Même octet vérifié, concurrence, fichier manquant, changement version, ancienne révision conservée.
- **Retour arrière :** Désactiver entrée signature; garder révisions.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-006 — Politiques et zones

- **Priorité :** P0. **Dépendances :** 005,001.
- **Périmètre candidat :** backend/apps/signatures, documents registry.
- **Travaux :** Policy versionnée, roles/order/capabilities, consentements, page/coords, validation A/B par type.
- **Critères d'acceptation / tests :** Politique figée; zones dans limites; rôle manquant et policy modifiée rejetés.
- **Retour arrière :** Désactiver nouvelles politiques; conserver snapshots.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-007 — Signature Core

- **Priorité :** P0. **Dépendances :** 005,006.
- **Périmètre candidat :** backend/apps/signatures, config/urls; OpenAPI.
- **Travaux :** Requests/participants/sessions, états, challenge, TTL, idempotence, scope, contrôle droits, erreurs.
- **Critères d'acceptation / tests :** Tests transitions, expired/replay, wrong doc/tenant, concurrence, non autorisé.
- **Retour arrière :** Flag OFF; demandes annulées proprement; preuves préservées.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-008 — Evidence Vault

- **Priorité :** P0. **Dépendances :** 007,003.
- **Périmètre candidat :** backend/apps/signatures/evidence; stockage.
- **Travaux :** Manifest canonique, chiffrement enveloppe, key refs, AAD, accès distinct, purge/hold, staging et cleanup crash.
- **Critères d'acceptation / tests :** Corruption/clé erronée détectées, aucun secret/log/PII, restauration et accès négatif.
- **Retour arrière :** Désactiver collecte; conserver clés et preuves; recovery contrôlé.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-009 — PDF et gel éditeur

- **Priorité :** P0. **Dépendances :** 005,007.
- **Périmètre candidat :** backend/apps/documents/pdf.py, services.py; frontend editor sous-PR.
- **Travaux :** Protéger toutes voies de mutation; sandbox renderer, allowlist, ressources, versions et avenants; UI désactiver édition gelée.
- **Critères d'acceptation / tests :** Refus API/admin/worker après gel, test SSRF/file, PDF réel; aucune régression éditeur libre.
- **Retour arrière :** Flag signature OFF; garde sur révisions existantes maintenue.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-010 — Audit/outbox métier

- **Priorité :** P0. **Dépendances :** 007,008,009.
- **Périmètre candidat :** backend/apps/audit, signatures/events.
- **Travaux :** Outbox transactionnelle, retry/dédup, audit, projections après artefact vérifié, reconciliation.
- **Critères d'acceptation / tests :** Crash/retry/concurrence, aucune double projection, audit sans payload sensible; G2.
- **Retour arrière :** Suspendre consommateurs, rejouer idempotent, conserver événements.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-011 — Capture web universelle

- **Priorité :** P0. **Dépendances :** 007,008,009.
- **Périmètre candidat :** frontend/src/features/signatures; API capture validée.
- **Travaux :** Pointer Events, canvas/preview, consent, resize, cancel, erreurs, clavier/mobile; rendu seulement sans autorisation biométrique.
- **Critères d'acceptation / tests :** Tests souris/touch/stylet simulés, données absentes, capture vide, annulation; e2e réel.
- **Retour arrière :** Flag OFF, aucune collecte persistante.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-012 — Ink engine

- **Priorité :** P0. **Dépendances :** 011.
- **Périmètre candidat :** frontend/src/features/signatures/capture; package si justifié.
- **Travaux :** Rendu vectoriel, lissage séparé du raw, limites, schéma v1 et contrôle qualité, provenance.
- **Critères d'acceptation / tests :** Golden traces synthétiques, rendu stable, raw inchangé, pressure manquante explicite.
- **Retour arrière :** Fallback renderer validé sans perte de preuve.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-013 — Wacom STU natif

- **Priorité :** P0. **Dépendances :** 012,002 (droits SDK/matériel),003 (données réelles).
- **Périmètre candidat :** adaptateur device; tests mocks et matériel.
- **Travaux :** Prototype SDK officiel, capacités, pression/temps selon device, disconnect, capture/cancel ; droits redistribution.
- **Critères d'acceptation / tests :** Recette physique modèles approuvés, matrice, aucune dépendance SDK commercial.
- **Retour arrière :** Désactiver STU; capture standard disponible si policy.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-014 — Device bridge

- **Priorité :** P0. **Dépendances :** 013 (prototype).
- **Périmètre candidat :** package bridge séparé; frontend adapter.
- **Travaux :** Loopback, pairing, origin/host, challenge signé, permissions USB, signature binaire/update, protocole versionné.
- **Critères d'acceptation / tests :** Tests origine hostile, replay, port non public, disconnect et mise à jour.
- **Retour arrière :** Révoquer appairage, désinstaller bridge; preuves intactes.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-015 — Wacom commercial

- **Priorité :** P0. **Dépendances :** 007,008,009,002,003.
- **Périmètre candidat :** backend provider et frontend adapter PR séparées.
- **Travaux :** Adapter SKU réel, validation licence, original proof, capability, annulation, erreurs, mapping tenant.
- **Critères d'acceptation / tests :** Sandbox et matériel sous contrat; expirée/refus; comparaison de preuve avec document.
- **Retour arrière :** Désactiver Connect; ne pas contourner licence.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-016 — Recette capture

- **Priorité :** P0. **Dépendances :** 012,013,014,015.
- **Périmètre candidat :** tests, runbook, docs.
- **Travaux :** Scénarios de branchement, modèles, navigateur, erreurs, coupure, performance et preuve; distinguer mocks.
- **Critères d'acceptation / tests :** G3 sur matériel réel Native/Connect; licences et limites documentées.
- **Retour arrière :** Pas d'activation matériel non certifié.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-017 — Contrat Titan

- **Priorité :** P0. **Dépendances :** 010,011.
- **Périmètre candidat :** reservations/confirmation.py, views, tests; FE séparée.
- **Travaux :** Intégrer policy satisfaite, projection marqueurs et papier déclaré. Respecter DEC-009 : signature du contrat exact et non expiré avant versement, puis versement confirmé et revalidation transactionnelle de disponibilité.
- **Critères d'acceptation / tests :** E2E contrat/confirmation/paiement : rejet du contrat expiré, paiement avant signature interdit, preuve ou marqueur forgé rejeté, ancien papier distingué.
- **Retour arrière :** Flag par tenant; pas de suppression preuves.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-018 — Contrat Hahitantsoa

- **Priorité :** P0. **Dépendances :** 010,011.
- **Périmètre candidat :** hahitantsoa/services.py, lifecycle, tests; FE séparée.
- **Travaux :** Même contrat et preuve distincte ; préserver DEC-009, validité contractuelle, séquence signature → versement contractuel → confirmation, frontière événement et libellés approuvés.
- **Critères d'acceptation / tests :** E2E Hahitantsoa, disponibilités, annulation, droits et non-régression.
- **Retour arrière :** Flag par tenant; historique intact.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-019 — Logistique

- **Priorité :** P1. **Dépendances :** 010,011.
- **Périmètre candidat :** logistics/models/services/views/tests; FE séparée.
- **Travaux :** Relier passation et retour, conserver exceptions avec motif/permission, distinguer signature et exception.
- **Critères d'acceptation / tests :** Tests existants + reçu électronique/exception non signée, objet autorisé.
- **Retour arrière :** Flag; conserver états et justificatifs.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-020 — Autres documents

- **Priorité :** P1. **Dépendances :** 017,018,019,006.
- **Périmètre candidat :** documents/registry/templates; métier par lot; FE séparée.
- **Travaux :** Matrice A/B signataires, zones et politiques pour devis, avenants, BL, factures, reçus, préparation etc.
- **Critères d'acceptation / tests :** Tests par famille, original/avenant, UI approuvée; G4.
- **Retour arrière :** Désactiver par type, anciennes preuves intactes.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-021 — Marketplace

- **Priorité :** P1. **Dépendances :** 007,015,004.
- **Périmètre candidat :** integrations, signatures, identity; FE admin séparée.
- **Travaux :** Registry, capabilities, configuration/secret ref, choix policy, santé, quota/expiration, audit.
- **Critères d'acceptation / tests :** Deux tenants, pas de secret exposé, fournisseur indisponible, no downgrade.
- **Retour arrière :** Désactiver provider; pas de perte documents.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-022 — signotec et DocuSign

- **Priorité :** P1. **Dépendances :** 021,003 (juridique).
- **Périmètre candidat :** providers/signotec, providers/docusign (PR séparées).
- **Travaux :** SDK signotec sandbox; DocuSign OAuth/Go-Live, HMAC raw body, account mapping, webhook retry et réconciliation.
- **Critères d'acceptation / tests :** Contract tests, licence/droit, callbacks dupliqués/hors ordre, sandbox; matériel selon provider.
- **Retour arrière :** Révoquer tokens avec autorisation, désactiver provider.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-023 — Trust PDF et Verify

- **Priorité :** P0. **Dépendances :** 008,009,010.
- **Périmètre candidat :** signatures/trust, documents; portail FE séparé.
- **Travaux :** Scellement pyHanko évalué, certificat entreprise/TSA si applicable, hash original/final, rapport multidimensionnel, QR opaque.
- **Critères d'acceptation / tests :** Validation indépendante, altération, certificat non fiable, accès public sans fuite; G5 avec restore TS-029.
- **Retour arrière :** Désactiver nouveau scellement; préserver et vérifier anciennes preuves.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-024 — Signature distante

- **Priorité :** P1. **Dépendances :** 010,011,023.
- **Périmètre candidat :** signatures/remote, notifications; FE séparée.
- **Travaux :** Token hashé à usage limité, identité proportionnée, révocation, consentement, notification, rate limit.
- **Critères d'acceptation / tests :** Expiration/rejeu, document changé, destinataire erroné, lien partagé, tests mail sandbox.
- **Retour arrière :** Révoquer invitations; désactiver remote.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-025 — Offline sync

- **Priorité :** P1. **Dépendances :** 010,012,023.
- **Périmètre candidat :** signatures/sync, frontend offline ou bridge.
- **Travaux :** Préautorisation signée, TTL, stockage chiffré, sync idempotente, revalidation des permissions/policy.
- **Critères d'acceptation / tests :** Perte réseau/énergie, reboot, horloge modifiée, révocation, duplicate; pas de confirmation avant sync.
- **Retour arrière :** Stop tickets; purge locale selon politique; réconciliation.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-026 — Biométrie statistique

- **Priorité :** P1 R&D. **Dépendances :** 003,012.
- **Périmètre candidat :** signatures/biometrics R&D isolée; benchmarks sans données client.
- **Travaux :** Dataset autorisé, qualité, caractéristiques, DTW, seuil/calibration, modèles versionnés, partitions par personne.
- **Critères d'acceptation / tests :** FAR/FRR/EER/FTA/FTE, intervalles, reproductibilité, aucun blocage automatique ; pas d'activation.
- **Retour arrière :** Flag OFF, isoler modèles/datasets, purge autorisée.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-027 — IA et comparaison Wacom

- **Priorité :** P2 R&D. **Dépendances :** 026,016 (pour comparaison),003.
- **Périmètre candidat :** R&D isolée, docs benchmarks.
- **Travaux :** Tester modèles temporels/siamois; mêmes conditions, signataires séparés; benchmark Wacom GSV selon licence.
- **Critères d'acceptation / tests :** Revue indépendante, critères préenregistrés et incertitude ; G6 seulement après autorisation.
- **Retour arrière :** Revenir baseline validée ou désactiver biométrie.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-028 — Entitlements et usage SaaS

- **Priorité :** P0 SaaS. **Dépendances :** 004,021,010.
- **Périmètre candidat :** subscriptions, integrations, signatures.
- **Travaux :** Droits/quota serveur par tenant, événements uniques, BYOL vs Native, réconciliation facturation.
- **Critères d'acceptation / tests :** Concurrence quota, downgrade abonnement, tenant isolation, comptage sans doublon.
- **Retour arrière :** Suspendre facturation/activation, garder ledger.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-029 — Exploitation et recovery

- **Priorité :** P0 SaaS. **Dépendances :** 004,008,010.
- **Périmètre candidat :** runbooks/infra sous-PR autorisée.
- **Travaux :** Observabilité sans PII, alertes, backup DB/objects/KMS, restore, incident, rotation, RPO/RTO convenus.
- **Critères d'acceptation / tests :** Restauration réelle isolée, preuves vérifiées, incident simulé; contribuer G5.
- **Retour arrière :** Revenir configuration sûre; pas de purge/destruction.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-030 — API/SDK partenaires

- **Priorité :** P2. **Dépendances :** 023,024,028,029.
- **Périmètre candidat :** packages SDK, API versionnée, docs.
- **Travaux :** Contrat stable, auth scopes tenant, quotas, webhooks signés, version/deprecation et exemples synthétiques.
- **Critères d'acceptation / tests :** Contract tests, sécurité, compatibilité, revue de distribution et licence.
- **Retour arrière :** Désactiver clé/API nouvelle version; dépréciation contrôlée.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## TS-031 — Pilote et SaaS readiness

- **Priorité :** P0 SaaS. **Dépendances :** 016,020,021,023,028,029 (+022/024/025 si proposés; 027 si biométrie active; 030 si API publique).
- **Périmètre candidat :** docs/audits et runbooks; aucun déploiement sans humain.
- **Travaux :** Pilote synthétique puis autorisé, audit indépendant, tests charge/DR, conformité/contrats, support, recette client; release checklist.
- **Critères d'acceptation / tests :** G0–G5/G7 + G6 si biométrie; acceptation humaine, exact-SHA CI et rollback test.
- **Retour arrière :** Couper flags/tenant onboarding; restauration contrôlée et conservation preuve.
- **Preuves :** diff borné, rapport de validation, PR/CI exact-SHA et décision d'activation si applicable ; mettre à jour 05_STATUS.md.

## Répartition produit à formaliser lors de TS-001

Le responsable confirme : ERP Ergon complet et validé d'abord, clone commercial SaaS ensuite. TS-004 et les composants communs restent préparés ; les tâches exclusivement commerciales (onboarding multi-entreprise, offre/abonnements/quotas et distribution générique) seront affectées au produit dérivé lors de la revue du chemin critique. Voir [stratégie produit](00_MASTER_PLAN.md). Les dépendances et gates existants restent en vigueur jusqu'à décision ADR explicite. Ne pas créer le clone ni activer SaaS partagé à ce stade.
