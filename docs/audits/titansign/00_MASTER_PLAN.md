# 00 — Master plan TitanSign

## 1. Objectif produit

Deux offres partageant un socle : Native (capture propriétaire sur souris, tactile, stylet, Wacom STU bas niveau ; biométrie avancée en R&D) et Connect (abonnements clients Wacom puis signotec et DocuSign, droits contractuels vérifiés). L'objectif concurrentiel est une meilleure couverture ERP, choix fournisseurs, expérience et autonomie ; la supériorité biométrique n'est pas acquise. Aucun contournement de licence ni reproduction de format propriétaire non autorisée. Le nom TitanSign reste provisoire.

## 2. Architecture

```mermaid
flowchart TD
  ERP[ERP documents et workflows] --> CORE[Signature Core: politiques, demandes, participants]
  CORE --> N[Native capture]
  CORE --> C[Connect: Wacom, signotec, DocuSign]
  N --> D[Device adapter: Pointer Events, STU, bridge]
  N --> B[Biometric R&D]
  C --> E[Evidence Vault]
  N --> E
  CORE --> E
  E --> T[Trust: PDF, validation, audit]
  T --> O[Outbox et projections métier]
  CORE --> S[Entitlements et isolation tenant]
  N --> F[Offline préautorisé]
```

Monolithe modulaire Django/DRF + React/TS/Vite. Workers isolés pour PDF/biométrie ; aucune obligation Kubernetes. Ne pas créer de packages vides. Réutiliser documents, identity, audit, reservations, hahitantsoa, logistics. Le domaine signatures orchestre, documents est propriétaire des révisions, identity des droits, les domaines métiers de leurs transitions. L'adaptateur matériel n'est pas un fournisseur de signature. Contrats de capacités côté serveur ; UI ne constitue jamais l'autorité. PostgreSQL transactionnel, Redis non source de vérité, stockage privé et chiffrement par enveloppe via coffre/KMS.

## 3. Livraison incrémentale

| Version | Périmètre | Conditions |
|---|---|---|
| V0.1 Foundation | Signature non biométrique, versions, preuves, contrats pilote | G0/G1/G2, G4 selon périmètre |
| V0.2 Hardware | Wacom Native STU et Connect commercial, recette physique | G3 + droits licence et juridique pour données dynamiques |
| V1.0 SaaS | Isolation complète, abonnements, logistique, scellement, support, portail, connecteurs approuvés | G0–G5 et G7 ; G6 obligatoire seulement si biométrie de comparaison activée |
| V2.0 Trust & AI | Vérification dynamique validée, API/SDK partenaire, extension hardware | G6 et G7 réévalués |

Aucune signature papier historique n'est convertie en signature biométrique. Le parcours papier déclaré reste distingué. Aucun changement des règles de [DEC-009](../../decisions/DEC-009-reservation-contract-sequencing-and-access-rules.md) : contrat admissible et non expiré signé avant tout versement de réservation, versement contractuel reçu avant confirmation, revalidation transactionnelle de la disponibilité, autorisation et audit. Conserver la frontière Titan/Hahitantsoa et le libellé métier Hahitantsoa « versement contractuel ». Les zones et signataires doivent respecter Documents A/B et les écrans validés.

## 4. Ordre des travaux

G0 = TS-000 + TS-001 ; lancer TS-002 (licence) et TS-003 (juridique) indépendamment. TS-004 isolation puis TS-005 à TS-010 socle. Ensuite branches séparées Native TS-011/012/013/014/016 et Connect TS-015 ; TS-017/018/019/020 relient métier. TS-021/022 marketplace. TS-023 confiance et TS-024/025 signature distante/offline. TS-026/027 recherche indépendante. TS-028/029/030/031 industrialisation. TS-023 et TS-029 peuvent être avancés dès que leurs dépendances sont satisfaites ; le pilote SaaS exige leur réussite. Voir graphe de dépendances par lot dans le backlog. Un lot est un résultat, pas nécessairement une seule PR : séparer backend, frontend et documentation selon AGENTS.md ; pas de deux agents sur les mêmes fichiers. Pas de dépendance implicite sur tous les lots précédents.

## 5. Gates

| Gate | Preuve de sortie |
|---|---|
| G0 | Baseline dynamique et ADR/politiques validés, écarts documentés |
| G1 | Isolation DB/ORM/API/cache/fichiers/queues, rôle app réel, migration réversible testée |
| G2 | Révisions gelées, policy/session/preuves, rendu sécurisé, concurrence et rejeu testés |
| G3 | Native et Wacom commercial testés sur matériel/licence approuvés ; matrice OS/navigateur/SDK |
| G4 | Régression contrat signé avant paiement, expiration, versement contractuel, disponibilité, logistique, avenant et papier ; UI validée conservée |
| G5 | PDF/scellement/validation indépendante, sécurité et restauration des preuves |
| G6 | Base juridique, données autorisées, benchmark indépendant avec incertitude, contrôle humain |
| G7 | Pilote, audit sécurité, exploitation, sauvegarde/restauration, entitlement et acceptation humaine |

Gate applicable à une version = obligatoire. Un gate bloqué n'autorise pas une baisse de sécurité. Statuts et preuves dans 05_STATUS.md. Toutes les cibles de performance sont proposées, pas mesurées. Les services de confiance qualifiés restent à externaliser lorsque requis ; pas de prétention à une certification personnelle ou eIDAS.

## 6. Gestion du chantier

Priorités P0 : sécurité/intégrité/client Wacom/SaaS ; P1 : extension métier/fournisseurs/offline ; P2 : R&D et API publique. Le lot matériel existant (Raspberry Pi/Xprinter) reste suivi dans la file officielle. Ne pas faire passer le chantier pour une validation de production. La file officielle conserve le contrôle d'allocation ; le backlog TS donne le détail. Seul le responsable humain peut fusionner. Documenter tout écart d'architecture via ADR et la décision d'activation par entreprise. Les données biométriques et les secrets sont exclus du dépôt public. Les estimations précédentes ne sont pas des engagements ; replanifier à partir des mesures TS-000.

## Stratégie produit confirmée par le responsable — 2026-12-03

Terminer entièrement et valider le projet Hahitantsoa-Titan ERP pour le groupe Ergon, puis cloner le code de la version stabilisée dans un projet indépendant et le transformer en ERP SaaS générique de location et d'événementiel, utilisable par toute entreprise de ce secteur. Ergon reste l'unique entreprise utilisatrice du projet initial ; Titan et Hahitantsoa sont des volets métier internes. Ne pas créer le clone maintenant.

- Priorité actuelle : fonctionnalités ERP et TitanSign pour Ergon, qualité et non-régression, composants réutilisables, séparation entre identité d'entreprise et activité métier. Préparer les interfaces et éviter de nouveaux couplages aux noms de marques sans modifier les parcours approuvés.
- Produit dérivé : identité et paramétrage génériques, onboarding des entreprises, isolation complète, abonnements, quotas, administration SaaS, packaging commercial et licences redistribuables. Ces travaux de commercialisation ne doivent pas retarder arbitrairement les fonctionnalités utiles à Ergon. Déterminer explicitement la répartition des sous-lots lors de la revue ADR ; ne pas supprimer de critères ni déclarer G0/G1 validés par cette décision.
- Clonage futur : tag/SHA de référence validé ; nouveau dépôt et environnement indépendants, code et fixtures synthétiques seulement ; exclure données métier, utilisateurs réels, fichiers privés, biométrie, secrets, sauvegardes et licences privées ; vérifier droits d'auteur/licences et historique Git avant distribution. Renouveler secrets et identités techniques ; auditer les dépendances. Maintenir le projet original et une stratégie de propagation des correctifs communs.
- G1/G7 et autres gates du plan restent obligatoires avant activation SaaS commerciale ; aucun deuxième tenant réel dans Ergon. La recette G0, le contrat documentaire exact, les tests de sécurité et la revue juridique/matérielle restent requis pour les fonctionnalités concernées. Les travaux isolés de préparation peuvent être révisés sans activation ni migration. Les changements de dépendances formels du backlog passent par la revue ADR ; aucun contournement implicite.

Références techniques : [OWASP isolation multi-tenant](https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html), [Django deployment checklist](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/).
