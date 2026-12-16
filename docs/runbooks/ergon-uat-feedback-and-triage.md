# Processus de Retours Utilisateurs et Triage — Recette Collective ERP Ergon

Ce document définit la procédure simple de remontée d'anomalies et d'améliorations par les employés Ergon durant la recette collective, ainsi que le cycle de traitement par lots cohérents sur `main`.

---

## 1. Fiche de remontée d'anomalie (à copier par l'employé)

Chaque retour comporte l'en-tête de contexte (date, employé) et les **8 éléments métier obligatoires** ci-dessous :

```markdown
### Retour Recette ERP Ergon
- **Date / Heure :** AAAA-MM-JJ HH:MM
- **Employé & compte utilisé :** <Prénom Nom> (`<identifiant>`)
- **Activité concernée :** [ ] Titan (Location matériel)  [ ] Hahitantsoa (Événementiel)  [ ] Transversal
- **Rôle utilisateur :** [ ] Direction  [ ] Commercial  [ ] Comptabilité  [ ] Logistique  [ ] Autre : ___
- **Écran concerné :** (ex. Détail réservation Titan `#142`, Facturation, Caisse, Préparation stock, Signature)
- **Action effectuée :** (étapes exactes réalisées avant le problème)
- **Résultat attendu :** (ce qui devrait se passer selon le métier Ergon)
- **Résultat constaté :** (message d'erreur exact, blocage, valeur incorrecte ou comportement observé)
- **Capture d'écran expurgée :** (masquer tout mot de passe, jeton ou donnée client réelle — utiliser uniquement des données synthétiques)
- **Priorité métier ressentie :** [ ] P0 Critique  [ ] P1 Bloquant  [ ] P2 Contournable  [ ] P3 Ergonomie
```

> **Règle de confidentialité :** n'inclure jamais de mot de passe, de fichier `.env`, de données personnelles réelles ou de coordonnées bancaires réelles dans une capture ou un ticket.

---

## 2. Classification officielle des retours (P0 à P3)

| Priorité | Définition | Exemples | Traitement |
|---|---|---|---|
| **P0 — Critique** | Sécurité, fuite de données, perte de données, intégrité financière/comptable ou blocage critique de l'application. | Contournement RBAC, double paiement/facturation incohérente, corruption de preuve TitanSign, crash serveur généralisé. | **Correctif immédiat** en priorité absolue, qualification complète, CI exacte, fusion humaine dédiée et mise à jour immédiate de la recette. |
| **P1 — Bloquant métier** | Une étape clé d'un parcours métier Titan ou Hahitantsoa ne peut pas être menée à terme sans contournement acceptable. | Impossible d'émettre un contrat V1, de valider un avenant, de finaliser une signature interne, d'encaisser ou de sortir du stock. | Regroupé dans le **lot correctif prioritaire** en cours (délai court), qualifié sur les deux activités avant mise à jour. |
| **P2 — Contournable** | Dysfonctionnement réel mais un contournement simple permet de poursuivre le travail. | Filtre imparfait, libellé ambigu, rafraîchissement manuel nécessaire après action. | Regroupé dans le **lot correctif hebdomadaire/bi-hebdomadaire** cohérent par domaine. |
| **P3 — Ergonomie / Amélioration** | Confort d'utilisation, clarté visuelle, raccourci ou suggestion d'évolution non bloquante. | Ordre de colonnes, libellé de bouton, amélioration du tutoriel ou du tableau de bord. | Consolidé dans un **lot d'amélioration UX** planifié après arbitrage du propriétaire. |

---

## 3. Cycle de traitement par lots cohérents (sans micro-PR)

1. **Collecte & reproduction** : chaque retour est reproduit dans un environnement isolé sur le SHA courant de `main` avec le même rôle et la même activité (Titan ou Hahitantsoa).
2. **Regroupement par lot cohérent** :
   - Les corrections **P0** sont traitées immédiatement.
   - Les corrections **P1/P2/P3** compatibles sont regroupées en un **lot thématique cohérent** (ex. lot Commercial/Facturation, lot Logistique, lot Ergonomie) afin d'éviter les micro-PR et les micro-validations répétitives.
3. **Implémentation & qualification** :
   - Correction sur une branche dédiée issue de `main`.
   - Tests unitaires/intégration couvrant le cas reproduit + non-régression Titan & Hahitantsoa.
   - Revue indépendante + CI exacte verte sur le SHA publié.
4. **Validation humaine & fusion sur `main`** :
   - Aucune fusion automatique : le propriétaire valide et fusionne sur `main`.
   - Vérification de la CI exacte sur `main` après fusion.
5. **Mise à jour protégée de la recette collective** :
   - Exécution de `bash deploy/collective-uat/ergon-collective.sh update-from-main`.
   - **Sauvegarde préalable obligatoire + migrations forward-only : les dossiers, comptes, documents et preuves créés par les employés ne sont jamais écrasés.**
6. **Contre-vérification utilisateur** :
   - Les employés ayant remonté les retours confirment la résolution directement sur la recette collective mise à jour et mettent à jour le PV UAT modifiable.
