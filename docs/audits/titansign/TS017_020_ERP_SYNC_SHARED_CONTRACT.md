# Contrat d'intégration partagé Codex (ERP-SYNC) / Gemini (TitanSign) — TS-017 à TS-020

- **Statut** : **PROPOSITION DE CONTRAT PARTAGÉ** (aucune écriture hors périmètre effectuée sur les fichiers ERP-SYNC)
- **Baseline de référence** :
  - `main` : `1ef7b9201924d2eec8d9bf11cf8e4ef49c53494e` (incluant ERP-SYNC `#993` fusionné à `03337b8f1356e096eef487725997010e9edee4cc`)
  - `integration/titansign-core` : `40979f5f89629c921742389bf220393c5dd0fda0`
  - Candidat TitanSign backend : PR `#1001` (`9dd0256d99b1213121aaa4609bf4b8a1a450b6ee`)
- **Séparation des responsabilités (source unique de vérité)** :
  - **ERP-SYNC (propriété Codex)** : unique propriétaire de `backend/apps/documents/operational_revision.py` (`OPERATIONAL_CONTRACT_TEMPLATES`, `lock_operational_document_dossier`, `current_operational_application`, `lock_operational_document_revision`), des révisions contractuelles (`ContractRevisionApplication`), des proformas/contrats/avenants/factures/avoirs, des paiements et des écritures logistiques/stock.
  - **TitanSign (propriété Gemini)** : unique propriétaire de `backend/apps/signatures/**` (émission de demandes de signature, gel de révision PDF `operational_revision_store.py`, politique figée `#990`, Vault append-only, finalisation atomique `finalization_transaction.py`, outbox unique `outbox_store.py` et vérification/projection opérationnelle atomique `operational_finalization.py`).
  - **Règle d'or** : zéro duplication de la logique SYNC dans TitanSign ; zéro écriture directe de TitanSign dans les tables métier ERP-SYNC ; toute projection métier passe par un callback `apply_erp_projection(receipt: OperationalFinalizationReceipt, using: str)` fourni par le domaine ERP-SYNC dans la **même transaction PostgreSQL** que `consume_operational_outbox_event_atomic`. En l'absence d'adaptateur monté, TitanSign conserve l'état explicite **`ProjectionStatus.UNPROJECTED`** (outbox différé ou reçu `unprojected`) sans aucun effet métier fictif.

---

## Matrice des 7 raccordements Ergon (Titan & Hahitantsoa)

| # | Parcours métier | Propriétaire ERP-SYNC (Codex) | Propriétaire TitanSign (Gemini) | Contrat d'interface exact & invariant |
|---|---|---|---|---|
| 1 | **Dernier proforma accepté → contrat initial** | Transforme le proforma accepté en contrat initial versionné (DEC-009 : un proforma ne déclenche jamais d'acompte ni de préparation) et expose le `DocumentInstance` PDF privé + checksum SHA-256. | N'émet aucune demande de signature contractuelle sur proforma ; valide `template_key` et checksum exact. | `DocumentInstance.pdf_content_checksum` + `pdf_storage_path` canonique sous verrou dossier. |
| 2 | **Modification du contrat initial avant signature** | Génère une nouvelle révision contractuelle avant signature et invalide/remplace le document antérieur non signé. | `operational_revision_store.py` rejette toute substitution de SHA-256 pour une même `revision_id` et impose un nouvel identifiant de révision pour tout nouveau PDF (append-only, aucune réécriture). | `UNIQUE (tenant_id, document_id, pdf_sha256)` + immutabilité trigger PostgreSQL. |
| 3 | **Signature du contrat et confirmation après acompte (DEC-009)** | Consomme l'événement de finalisation vérifié via son adaptateur transactionnel ; enregistre la signature contractuelle ; impose contrat signé non expiré avant versement et acompte + revalidation disponibilité avant confirmation. | Émet la demande (`erp_issuance.py` + politique figée `0003`), collecte preuve Vault (`employee_capture_service.py`), finalise + met en outbox (`finalization_transaction.py`), consomme l'outbox (`outbox_store.py` + `operational_finalization.py`) avec vérification `finalization_manifest(binding)`. | Aucune confirmation sur capture seule, callback seul ou ticket offline. |
| 4 | **Import et revue d'un document signé sur papier** | Stocke le scan en stockage privé et expose le dossier/document verrouillé. | `paper_scan.py` / `paper_scan_service.py` / `paper_scan_review.py` (`#980`) vérifient l'original/révision, l'uploader et la validité, et consignent une revue bornée distincte d'une capture électronique/biométrique. | Jamais de confirmation sur simple déclaration ou upload non vérifié. |
| 5 | **Avenants successifs** | `operational_revision.py` (`lock_operational_document_dossier`, `current_operational_application`, `lock_operational_document_revision`) résout la `ContractRevisionApplication` effective la plus récente. | Consomme `effective_contract_application_id` en lecture seule pour lier la révision opérationnelle (`operational_issuance.py`, `operational_revision_store.py`) et refuse tout document lié à une révision obsolète ou annulée. | Source unique de provenance contractuelle : `backend/apps/documents/operational_revision.py` (`#993`). |
| 6 | **Signature des bons de livraison et de retour** | Verrouille le dossier + l'événement logistique (`outbound`/`return`) et consomme le reçu vérifié dans son adaptateur de passation (sans considérer le marqueur legacy `complete_handover_passation` comme preuve électronique). | `operational_issuance.py` + `operational_finalization.py` imposent un `event_id` non nul pour `titan.delivery_note.v1`, `hahitantsoa.delivery_note.v1` et `shared.return_note.v1`, et rejettent tout `event_id` sur les documents non-passation. | Transition atomique `unprojected -> projected` sous verrou `(tenant_id, outbox_event_id)` + `manifest_sha256` canonique. |
| 7 | **Synchronisation documentaire, financière et logistique** | Projette atomiquement les effets stock, passation, facturation et clôture dans sa propre base/services en recevant `OperationalFinalizationReceipt`. | Garantit l'idempotence durable (`PRIMARY KEY (tenant_id, outbox_event_id)` + `SELECT ... FOR UPDATE` + rollback atomique commun avec l'outbox unique `titansign_finalization_outbox`). | Unité de travail PostgreSQL commune ; aucun doublon sous concurrence, crash ou rejeu. |

---

## Prérequis de mise en œuvre coordonnée

1. Validation et fusion humaine de `#1001` (dans `integration/titansign-core`), puis alignement de branche avec `main` (contenant `#993`).
2. Montage explicite, côté ERP-SYNC (tâche Codex dédiée), de l'adaptateur `apply_erp_projection(receipt, using)` consommant `consume_operational_outbox_event_atomic` et des contrats d'interface `references-only/` (`erp_sync_issuance`, `erp_sync_projection`) après arbitrage conjoint.
3. Qualification E2E intégrée Titan + Hahitantsoa sur PostgreSQL réel (zéro contournement des étapes métier) avant toute clôture des gates **G4/G5**.
