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
