# 04 — Validation, sécurité, benchmarks et release

## Validation par lot
Suivre AGENTS.md et runbook officiel ; profil, task-start et scope guard requis. Commandes à exécuter dans WSL/worktree autorisé via erp-logged-run (ne pas les exécuter dans un poste non autorisé) : script backend quality ou erp-backend-compose-ci selon profil ; vérification migrations ; frontend npm ci, npm test, npm run build via wrappers ; browser runtime acceptance Playwright ; secret-scan, policy gate selon runbook. Ne pas remplacer ces scripts par une CI parallèle. Les commandes exactes et flags sont tirés du runbook au SHA du lot. Aucun test n'a été exécuté par cette PR documentation distante ; CI main antérieure vérifiée, CI de la PR à vérifier séparément.

| Cas | Assertion | Lots |
|---|---|---|
| Tenant A lit/mute objet B (API, ORM, admin, job, cache, stockage, export) | Refus, aucun effet secondaire, rôle app réel | 004,008,021,028 |
| PDF modifié, regeneration après gel, override HTML, template changé | Empreinte refusée, original conservé, nouvelle révision | 005,009,023 |
| Rejeu session, expiration, mauvais signataire/doc, double appel | Une seule capture autorisée ; aucun contrat confirmé | 007,010 |
| Upload trop grand, NaN/points invalides, SVG actif, contenu non fiable | Refus borné ; pas d'exécution script/SSRF/lecture fichier | 008,009,011 |
| Crash stockage/DB, retry worker, duplicate outbox | Réconciliation sans double effet ; aucun completed avant preuve | 008,010,029 |
| Déconnexion Wacom, permission WebHID refusée, appareil non reconnu | Annulation/erreur explicite, pas de downgrade | 013–016 |
| Bridge origin/host hostile, DNS rebinding, challenge replay | Refus ; pas d'accès commandes arbitraires | 014 |
| Licence expirée, entitlement retiré, changement provider | Refus et audit ; historique accessible selon droits | 015,021,028 |
| Webhook faux, dupliqué, hors ordre, compte fournisseur erroné | Auth, dedup et réconciliation serveur | 022 |
| Contrat signé avant versement + validité + disponibilité | DEC-009 : contrat non expiré, paiement refusé avant signature, versement reçu avant confirmation ; garde transactionnelle inchangée | 017,018 |
| Capture seule, exception logistique ou callback non validé | Aucun marqueur de contrat ni paiement de réservation débloqué | 007,010,017–019 |
| Papier déclaré, passation EXCEPTION, avenant | Pas de requalification biométrique ; original préservé | 017–020 |
| Scellement, TSA, chaîne invalide, fichier final modifié | Rapport indépendant, non vérifiable distinct de valide | 023 |
| Remote expiration/révocation, offline coupure/horloge/duplicate | Pas de confirmation avant validation ; reprise contrôlée | 024,025 |
| Purge, legal hold, restore DB+objects+keys | Preuves accessibles selon rétention ; restauration vérifiée | 008,029 |
| Biometric flag OFF, accès brut, export, entraînement | Refus par défaut, logs sans données | 003,026,027 |
| Mobile, clavier, lector écran, annulation | Parcours accessible sans perte silencieuse | 011,020,024 |

## Matrice hardware
Pour chaque modèle Wacom STU (430/540 candidats, 541 à qualifier séparément) noter version SDK/firmware, OS/navigateur/driver, mode direct/bridge, pression/timing réellement exposés, droits licence, connexion, cancel, déconnexion, capture multiple, latence, verdict et preuve anonymisée. Les mocks ne remplacent pas le matériel. WebHID n'est pas universel ; ne pas annoncer compatibilité non vérifiée. Même méthode pour signotec.

## Objectifs non fonctionnels (hypothèses, pas résultats)
P95 affichage tracé <=30 ms ; initialisation matériel <=2 s hors dialogue OS ; comparaison <=500 ms ; finalisation PDF standard <=3 s hors TSA externe ; disponibilité mensuelle cible 99,9 % (budget d'indisponibilité 0,001 * minutes du mois, définir fenêtre/exclusions avant mesure). Zéro perte de signature confirmée et zéro fuite inter-tenant dans scénarios de test. Définir machine, OS, version, navigateur, nombre de pages/participants, débit réseau, charge, warm/cold, taille échantillon et critères de succès avant tests. Publier percentiles, erreurs et intervalles, pas seulement moyenne. RPO/RTO à valider avec client, aucune promesse non testée.

## Recherche biométrique
Protocoles ISO/IEC 19795-1:2021 (version à revalider ; révision en projet). Ne pas traiter les données client pour R&D par défaut. Dataset licence et consentement/base validés, séparation entraînement/calibration/test par personne, sessions variées et différents périphériques, imitations et signataires non vus. Comparaison baseline DTW puis modèles temporels, contre GSV sous licence et conditions réellement comparables. Définir seuil opérationnel et cible avant test ; FAR = fausses acceptations / essais imposteurs, FRR = faux rejets / essais authentiques, EER sur courbes de seuil, FTA/FTE avec dénominateurs définis. Intervalles et dépendances entre essais de même signataire ; pas de revendication sur 0 erreur seul. Exemple : 3000 essais indépendants et 0 erreur donnent borne unilatérale 95 % de 1-0,05^(1/3000) ~0,10 % ; l'indépendance doit être justifiée. Comparer coût, qualité, taux d'échec et latence, revue humaine des décisions. Si comparateur ou jeu de données non disponible : benchmark incomplet, pas de marketing de supériorité. G6 nécessite revue indépendante et validation juridique distincte.

## Release gates
G0–G7 définis dans 00_MASTER_PLAN ; preuve attendue : date, commit, PR, environnement, commande, résultat, rapport, revue et décision humaine. G6 seulement si comparaison biométrique activée, collecte dynamique soumise dans tous les cas à validation juridique. V1 SaaS doit avoir isolation et restauration opérationnelles. Tout P0 non résolu bloque la fonctionnalité concernée. CI verte seule ne prouve ni conformité ni disponibilité. Ne pas déployer ni fusionner automatiquement.
