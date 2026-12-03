# TitanSign — point d'entrée unique

Statut : plan approuvé dans la conversation du 3 décembre 2026 ; documentation initiale proposée en PR, aucune fonctionnalité TitanSign livrée par cette PR. Baseline : `43c8bf8062e50a089483dbc53029cd114f2cc4fd` ; [CI main](https://github.com/raillersing/hahitantsoa-titan-erp/actions/runs/46479784643).

## Lire dans cet ordre

1. [Master plan](00_MASTER_PLAN.md) — vision, architecture, versions, gates.
2. [Baseline statique](01_BASELINE.md) — preuves, limites et audit dynamique à terminer.
3. [Spécification technique](02_TECHNICAL_SPEC.md) — données, API, capture, fournisseurs, sécurité, workflows.
4. [Backlog exécutable](03_BACKLOG.md) — 32 lots, dépendances, tests, rollback.
5. [Validation et benchmarks](04_VALIDATION.md) — recette, CI, conformité, critères de sortie.
6. [Suivi opérationnel](05_STATUS.md) — seule vue de progression TitanSign ; à tenir à jour avec les PR et preuves.
7. [Sources et décisions](06_REFERENCES_ADR.md) — liens officiels et décisions proposées.

8. [Complément d'audit et protocole TS-000](07_TS000_AUDIT_CONTINUATION.md) — baseline post-fusion et exécution restante.
9. [Modèle de menaces TS-003](08_TS003_THREAT_MODEL_DRAFT.md) — exigences et revue juridique à réaliser.

10. [Inventaire des modèles et migration multi-tenant TS-004](09_TS004_TENANT_MODEL_INVENTORY.md) — cartographie, invariants et sous-lots SaaS.

11. [Classification du schéma réel TS-004A](10_TS004A_SCHEMA_OWNERSHIP.md) — registre de propriété, relations et unicités observées en CI.

## Démarrage Codex

Lire d'abord [AGENTS.md](../../../AGENTS.md), [index orchestration](../../ai-agents/AI_ORCHESTRATION_INDEX.md), [file officielle](../../ai-agents/orchestrator-task-queue.md) et [runbook](../../ai-agents/agent-command-runbook.md). Ce dossier est un sous-chantier de la roadmap ERP, pas une nouvelle gouvernance. L'autorisation utilisateur porte sur le chantier TitanSign ; ne pas remplacer le Lot 8 matériel ni la recette commerciale existante. L'orchestrateur coordonne les priorités et la séparation des worktrees.

Première tâche : **TS-000**, audit dynamique en WSL/Codex, après validation de la PR documentaire #945 (fusion effectuée, CI main documentaire verte). TS-001 doit faire approuver les ADR et politiques métier. TS-002 et TS-003 peuvent avancer sur leurs périmètres indépendants. Aucune collecte de biométrie réelle, aucun déploiement, aucune donnée personnelle ni licence dans Git.

Le chemin docs/audits/titansign est choisi pour rester dans le périmètre agent-docs autorisé par AGENTS.md ; ne pas disperser les spécifications dans plusieurs dossiers concurrents. Après chaque lot : preuve, statut, prochain lot, gates, PR et CI exact-SHA. La fusion appartient au responsable humain.
