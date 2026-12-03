# 06 — Références et décisions à formaliser

## Sources officielles consultées le 2026-12-03
- [Wacom STU vs Signature SDK](https://developer-support.wacom.com/hc/en-us/articles/9354442487063-Differences-between-STU-and-Signature-SDKs), [événements stylet](https://developer-support.wacom.com/hc/en-us/articles/9354456160791-Can-I-access-pen-events-from-the-Signature-SDK), [Device Kit](https://developer-docs.wacom.com/docs/overview/device-kit/overview/) : bas niveau STU pour données du stylet, SDK haut niveau pour capture ; outils gratuits sous contrat, droits de redistribution à vérifier.
- [SDK JS](https://developer-docs.wacom.com/docs/sdk-for-signature/javascript/overview/), [licences](https://developer-docs.wacom.com/docs/sdk-for-signature/licensing/), [flux](https://developer-docs.wacom.com/docs/sdk-for-signature/javascript/dataflow/) : SDK/contrat commercial, données et secrets selon produit ; ne pas supposer abonnement existant compatible.
- [signotec API](https://www.signotec.com/en/help-centre/signopad-api/), [API/Web](https://docs.signotec.com/en/signopad-api-web/latest) : intégrations matérielles et web.
- [DocuSign Go-Live](https://developers.docusign.com/docs/esign-rest-api/go-live) : OAuth, autorisation compte et classification commerciale.
- [PointerEvent](https://developer.mozilla.org/fr/docs/Web/API/PointerEvent), [WebHID](https://developer.mozilla.org/en-US/docs/Web/API/WebHID_API) : compatibilité et contexte sécurisé à tester.
- [OWASP multi-tenant](https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html) : isolation couches, ressources et autorisations.
- [WeasyPrint sécurité](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html), [changelog](https://doc.courtbouillon.org/weasyprint/stable/changelog.html) : vérifier version réellement installée et avis sécurité, pas de vulnérabilité affirmée sans inventaire.
- [ISO/IEC 19795-1:2021](https://www.iso.org/standard/73515.html) et [projet de révision](https://www.iso.org/standard/93355.html) : cadre de test, version applicable à revalider.
- [Loi malgache 2014-025](https://www.commerce.mg/sites/default/files/inline-files/Loi-n%C2%B02014-025_signature%20electronique.pdf), [loi 2014-038 (NATLEX)](https://natlex.ilo.org/dyn/natlex2/natlex2/files/download/99469/MDG-99469.pdf) : références pour avis juridique, pas de conclusion de conformité. Aucun article interprété ici sans revue juridique.
- Références à vérifier durant TS-001/023 : [pyHanko](https://docs.pyhanko.eu/en/latest/cli-guide/signing.html), [PostgreSQL RLS](https://www.postgresql.org/docs/current/ddl-rowsecurity.html), format ISO de signature dynamique en vigueur et profil PAdES applicable. Les standards complets peuvent nécessiter accès/licence.

## ADR proposés (statut : à formaliser/valider TS-001)
| ID | Décision | Alternative rejetée / raison | Réévaluation |
|---|---|---|---|
| TS-001 | Monolithe modulaire | Microservices immédiats : complexité non justifiée | Charge et isolation mesurées |
| TS-002 | Providers et devices séparés | SDK commercial obligatoire : dépendance | Nouveau capteur |
| TS-003 | DocumentRevision immuable | Image collée au PDF mutable : preuve insuffisante | Jamais dégrader |
| TS-004 | Signataire distinct de l'opérateur | Marqueur seul : confusion d'identité | Politique identité |
| TS-005 | Tenant isolation transversale | Filtre frontend : insuffisant | Audit tous domaines |
| TS-006 | Evidence vault chiffré | Blob biométrique dans fiche client : risque | Juridique/KMS |
| TS-007 | Format natif versionné | FSS propriétaire comme modèle universel : lock-in | Standard confirmé |
| TS-008 | Bridge local contrôlé | Port réseau public : risque | Matériel/OS |
| TS-009 | Scellement indépendant | SDK capture assimilé à certificat : erreur | Prestataire de confiance |
| TS-010 | Offline préautorisé | Confirmation hors ligne sans validation : risque | Recette terrain |
| TS-011 | R&D biométrique isolée | IA non benchmarkée en production : risque | G6 |
| TS-012 | BYOL/BYOA sous contrat | Redistribution non autorisée : interdite | Licence |
| TS-013 | Projections historiques via services métier | Réécriture des workflows : régression | A/B |
| TS-014 | No silent downgrade | Fallback silencieux : preuve inadéquate | Politique |
| TS-015 | API partenaire après stabilité | API publique prématurée : dette | G7 |

Les ADR acceptés doivent rejoindre le registre canonique docs/adr via tâche autorisée ; ce tableau est une proposition et ne remplace pas les décisions existantes.

## Alignement normatif TS-001 — revue statique du 3 décembre 2026

Les décisions existantes prévalent sur toute proposition TitanSign. L'approbation du plan par le responsable ne remplace pas les revues indépendantes ni l'acceptation canonique des ADR nouveaux. Aucun changement de décision existante dans ce lot.

| Référence canonique | Application TitanSign | Condition d'acceptation |
|---|---|---|
| [ADR-002](../../adr/ADR-002-modular-django-monolith.md) | Monolithe modulaire conservé ; pas de nouveau service distribué par défaut | Transactions métier maintenues |
| [ADR-007](../../adr/ADR-007-private-sensitive-documents.md) | Preuves et PDF privés, stockage et téléchargements autorisés côté serveur | Aucune URL publique permanente, accès audités |
| [ADR-009](../../adr/ADR-009-django-sessions-and-backend-permissions.md) | Identité Django existante ; sessions et permissions serveur | Aucune autorisation déduite du frontend |
| [ADR-011](../../adr/ADR-011-rbac-policy.md) et amendement accepté 2026-11-06 | Dossiers partagés entre employés autorisés de la même entreprise ; attribution ≠ propriété ; owner_manager ≠ staff/superuser plateforme ; révocation effective | TS-004C doit préserver les capacités existantes dans un tenant et refuser le cross-tenant ; aucun réassignement massif sans plan validé |
| [DEC-005](../../decisions/DEC-005-reservation-confirmation-domain-contract.md), [DEC-006](../../decisions/DEC-006-reservation-sensitive-permissions-attribution-audit.md), [DEC-009](../../decisions/DEC-009-reservation-contract-sequencing-and-access-rules.md) | Contrat admissible non expiré signé avant versement ; confirmation seulement après paiement requis, revalidation de disponibilité et audit | Tests existants et nouveaux tests preuve électronique/papier, expiration, concurrence ; jamais assouplir ces invariants |
| [DEC-008](../../decisions/DEC-008-dossier-and-document-numbering-standards.md) | Préserver références existantes et règles de numérotation ; révision TitanSign distincte d'une renumérotation | Comparaison avant/après migration et validation métier |

Preuves de couverture existantes au SHA c187ec0f732637667080dcfd42d0f43614812012 : [test_payments_services.py](https://github.com/raillersing/hahitantsoa-titan-erp/blob/c187ec0f732637667080dcfd42d0f43614812012/tests/backend/test_payments_services.py) (rejets contrats non signés Titan/Hahitantsoa et expirés), [test_reservations_confirmation.py](https://github.com/raillersing/hahitantsoa-titan-erp/blob/c187ec0f732637667080dcfd42d0f43614812012/tests/backend/test_reservations_confirmation.py) (marqueurs, vérité documentaire, paiement et concurrence), [test_hahitantsoa_confirmation.py](https://github.com/raillersing/hahitantsoa-titan-erp/blob/c187ec0f732637667080dcfd42d0f43614812012/tests/backend/test_hahitantsoa_confirmation.py) (vérité et marqueurs, disponibilité et rollback). Ces tests ne prouvent pas la validité d'une future preuve TitanSign ; ajouter les scénarios lors de TS-017/018. La CI backend main [47079528731](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/47079528731) est verte, sans recette navigateur. Les nouveaux ADR restent à formaliser dans le registre canonique par le profil autorisé après G0.
