# 01 — Baseline et audit de départ

Date : 2026-12-03. Commit inspecté : 43c8bf8062e50a089483dbc53029cd114f2cc4fd. [Commit](https://github.com/raillersing/hahitantsoa-titan-erp/commit/43c8bf8062e50a089483dbc53029cd114f2cc4fd) ; [CI exacte](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/46479784643), état success constaté via GitHub ; aucune PR ouverte retournée lors du contrôle. Arbre Git : 1376 blobs, 1548 entrées, non tronqué (inventaire de la précédente étude sur le même SHA). Ce n'est pas une exécution de test locale ni un audit exhaustif ligne par ligne.

## Preuves statiques (liens figés au SHA)
- [documents/models.py#L128-L275](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/documents/models.py#L128-L275) : DocumentInstance : snapshots, références, checksum HTML et PDF, chemin PDF ; aucun tenant explicite dans ce modèle inspecté.
- [documents/runtime.py#L722-L747](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/documents/runtime.py#L722-L747) : SHA-256 HTML et stockage artefact.
- [documents/services.py#L1171-L1375](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/documents/services.py#L1171-L1375) : Génération PDF et édition/régénération ; ajouter garde de version gelée sur toutes les mutations.
- [documents/pdf.py#L30-L135](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/documents/pdf.py#L30-L135) : MockPDFGenerator interdit en production selon configuration ; WeasyPrint, checksum et chemin PDF.
- [documents/views.py#L626-L704](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/documents/views.py#L626-L704) : Accès artefact privé ; réutiliser et auditer object-level permission.
- [documents/registry.py](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/documents/registry.py) : Familles de documents métier ; politique par type, pas d'obligation uniforme.
- [reservations/confirmation.py#L94-L166](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/reservations/confirmation.py#L94-L166) : Préconditions marqueur contrat signé et vérité documentaire, acompte ; conserver confirmation transactionnelle.
- [reservations/confirmation.py#L458-L507](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/reservations/confirmation.py#L458-L507) : Action historique mark contract signed ; migration contrôlée vers preuve.
- [hahitantsoa/services.py#L1098-L1130](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/hahitantsoa/services.py#L1098-L1130) : Marqueur historique signature Hahitantsoa.
- [logistics/models.py#L88-L162](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/logistics/models.py#L88-L162) : Statuts de passation, reçu/exception et attribution.
- [logistics/services.py#L470-L535](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/logistics/services.py#L470-L535) : Mutation de la signature logistique existante.
- [logistics/tests/test_signature.py](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/logistics/tests/test_signature.py) : Tests reçu/exception et droits ; ajouter scénarios électroniques.
- [identity/models.py](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/identity/models.py) : Rôles, affectations, sessions ; isolation organisation à démontrer.
- [identity/authorization.py](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/identity/authorization.py) : Capacités serveur à étendre.
- [audit/models.py](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/backend/apps/audit/models.py) : Journal existant ; ajouter périmètre tenant et preuves append-only.
- [DocumentsHubPage.tsx](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/frontend/src/prototype/DocumentsHubPage.tsx) : hub PDF et aperçu à étendre.
- [DocumentLiveEditorModal.tsx](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/frontend/src/DocumentLiveEditorModal.tsx) : éditeur existant à protéger après gel.
- [capabilities.ts](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/frontend/src/capabilities.ts) : présentation des capacités du serveur.
- [CI](https://github.com/raillersing/hahitantsoa-titan-erp/blob/43c8bf8062e50a089483dbc53029cd114f2cc4fd/.github/workflows/ci.yml) : backend quatre shards, frontend, Playwright, policy gate ; conserver les wrappers.
- [Queue](../../ai-agents/orchestrator-task-queue.md) : transformation et corrections client déclarées terminées ; Lot 8 matériel actif. Le README/F128 historique ne doit pas être utilisé seul pour juger la maturité actuelle.

## Risques et écarts à vérifier
| ID | Gravité | Constat/risque | Réponse |
|---|---|---|---|
| R01 | P0 | L'éditeur peut régénérer un document ; protection de révision signée à établir | TS-005/009 |
| R02 | P0 | Marqueur métier ne prouve pas l'identité du signataire | TS-007/017/018/019 |
| R03 | P0 | Isolation multi-tenant non démontrée sur toute l'application | TS-004 |
| R04 | P0 | Licence Wacom client inconnue | TS-002/015 |
| R05 | P0 | Base juridique et traitement biométrique non validés | TS-003 |
| R06 | P0 | Rendu HTML non fiable : réseau/fichiers/ressources à auditer | TS-009 |
| R07 | P1 | Rejeu, double finalisation, pertes lors des crashs | TS-007/008/010 |
| R08 | P1 | Bridge/USB et compatibilité réelle inconnue | TS-013/014/016 |
| R09 | P1 | Références biométriques, qualité et biais non validés | TS-026/027 |
| R10 | P1 | Webhooks, comptes et licences tierces | TS-021/022 |
| R11 | P1 | Conservation/restauration et suppression légale | TS-008/029 |

## TS-000 à terminer par Codex
- Exécuter le task-start officiel avec profil assigné, worktree propre et scope autorisé ; relever HEAD, CI exacte, PR, worktrees, divergences avec queue.
- Inventorier routes, modèles, migrations, dépendances lockées/licences, politiques et toutes les mutations via service, API, admin, bulk/management commands, jobs et storage. Rechercher les marqueurs contrat/logistique/avenant et les bypass possibles. Vérifier les règles A/B. Relever versions effectives des bibliothèques sans lire de secrets.
- Exécuter les contrôles officiels (voir 04_VALIDATION) dans l'environnement prévu ; relever commandes, codes de sortie, traces et limitations ; ne pas utiliser une CI passée comme un test courant.
- Tester la génération PDF réelle et la récupération du même fichier, les accès objet, les accès réseau/fichier du renderer en environnement isolé, la concurrence, les droits de signature existants ; pas de production ni de données réelles.
- Produire un inventaire route→permission→service→modèle→test, matrice de tenants pour tous les domaines et liste des tests existants/manquants. Documenter dépendances incompatibles et findings avec sévérité/repro/test de correction.
- Mettre à jour ce fichier (annexe datée ou rapport lié) et 05_STATUS après revue indépendante. G0 reste non validé jusqu'à acceptation humaine.

Limites actuelles : pas de clone/worktree WSL accessible dans cette session, pas d'exécution de wrappers ou tests, pas de recette matérielle ni de contrat fournisseur, pas d'accès aux données réelles. Le présent dossier est une documentation distante, pas une preuve de réalisation TS-000.
