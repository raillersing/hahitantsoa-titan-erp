# 05 — Suivi opérationnel TitanSign

Dernière mise à jour : 2026-12-03. Baseline main 43c8bf8062e50a089483dbc53029cd114f2cc4fd, [CI success](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/46479784643). Plan initial écrit ; aucun lot runtime terminé. Les statuts ne sont pas des tests.

**Prochaine action : TS-000 audit dynamique** ([#946](https://github.com/raillersing/hahitantsoa-titan-erp/issues/946)). PR #945 fusionnée ; main 4e624f2e08d2047042e74150b985999352b68114, [CI documentaire exacte success](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47056275496). Backend, frontend et navigateur skipped. Voir [complément de baseline et protocole](07_TS000_AUDIT_CONTINUATION.md). La queue officielle conserve l'allocation des travaux, notamment le Lot 8 matériel existant. TS-002 et TS-003 peuvent préparer les éléments externes sans bloquer l'audit. Ne pas activer les fonctionnalités sensibles.

États : TODO, IN_PROGRESS, BLOCKED, REVIEW, MERGED_PENDING_MAIN_CI, DONE. DONE exige PR fusionnée, CI main exacte verte et preuves/cleanup selon gouvernance. Une validation externe peut rester BLOCKED alors que les tâches indépendantes avancent.

| Lot | Statut | Preuve / dépendance immédiate |
|---|---|---|
| TS-000 Baseline dynamique | IN_PROGRESS | Audit statique et deux tests PDF réels validés sur main ([run 47079528731](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47079528731)) ; inventaire DB et 9 tests logistiques #950 fusionnés, CI main [47082394458](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47082394458) verte ; autres contrôles et revue restants |
| TS-001 PRD et ADR | REVIEW | Plan initial en revue ; ADR définitifs après TS-000 |
| TS-002 Licence et matériel Wacom | BLOCKED | Produit/contrat/matériel client à identifier |
| TS-003 Menaces et conformité | IN_PROGRESS | [Modèle de menaces initial](08_TS003_THREAT_MODEL_DRAFT.md) ; revue technique et juridique à effectuer après TS-000 |
| TS-004 Tenant foundation | IN_PROGRESS | [TS-004A classification proposée du schéma réel](10_TS004A_SCHEMA_OWNERSHIP.md) ;  [Inventaire et stratégie préparatoire](09_TS004_TENANT_MODEL_INVENTORY.md) ; implémentation après G0 et revue |
| TS-005 Document revisions | TODO | 004 |
| TS-006 Politiques et zones | TODO | 005,001 |
| TS-007 Signature Core | TODO | 005,006 |
| TS-008 Evidence Vault | TODO | 007,003 |
| TS-009 PDF et gel éditeur | TODO | 005,007 |
| TS-010 Audit/outbox métier | TODO | 007,008,009 |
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

Ajouter une ligne après chaque lot/PR. Mettre les preuves à jour au SHA réellement fusionné. Ne jamais cocher un gate sans rapport et approbation. Si un lot est bloqué, indiquer propriétaire de la décision, raison et prochain lot indépendant.
