# TS-003 — Modèle de menaces initial et cadre de traitement

Statut : conception préliminaire, revue technique/juridique à réaliser après TS-000 ; aucune certification, aucun test d'intrusion ni autorisation de traitement. Ce document public expose des exigences défensives, pas des détails d'exploitation ni données client.

## Actifs et frontières de confiance
Actifs : PDF original/final, manifeste, consentement, identités, sessions, clés, preuve provider, capture dynamique (sensible), références biométriques, quotas et audit. Frontières : navigateur non fiable → API ; capteur/bridge local → navigateur ; Django → stockage/KMS/workers ; fournisseur tiers → webhooks ; tenant → autre tenant ; portail public → artefacts privés. Le poste peut être compromis ; une capture du stylet n'est pas une preuve absolue d'identité. Un certificat entreprise n'est pas celui du client.

## Registre des contrôles et preuves
| ID | Menace | Exigence défensive | Test / lot |
|---|---|---|---|
| T01 | Confusion document ou version | Révision immuable, hash serveur PDF exact, binding challenge/participant/policy | Changement d'octets, aperçu et hash concordants TS-005/007 |
| T02 | Rejeu ou double consommation | Session courte, challenge unique, atomicité, idempotency scoped | Concurrence et replay TS-007/010 |
| T03 | Usurpation signataire/opérateur | Identification proportionnée, consentement explicite, attributs distincts, alternatives papier | Tests identité et permissions TS-017/018 |
| T04 | Accès inter-tenant | Membership vérifiée, scope DB/API/cache/storage/jobs, RLS complémentaire, contraintes de relations | Matrice A/B tenant, rôle app réel TS-004 |
| T05 | Exfiltration de preuves | Chiffrement authentifié par enveloppe, clés séparées, journal sans PII, contrôle export et rétention | Corruption, mauvais contexte, restauration TS-008/029 |
| T06 | Altération post-signature | Original et final immuables, manifeste authentifié, vérification indépendante | Modification/revision/void TS-009/023 |
| T07 | Contenu documentaire non fiable | Rendu isolé, ressources allowlist, aucune URL/fichier arbitraire, limites CPU/mémoire | Tests synthétiques de rendu TS-009 |
| T08 | Bridge ou périphérique non autorisé | Appairage explicite, origine et challenge contrôlés, moindre privilège, signature binaire/update | Tests locaux adverses isolés TS-014 |
| T09 | Fournisseur externe ou webhook non fiable | Vérifier compte, signature webhook selon provider, dedup et réconciliation API ; fail closed | Sandbox TS-015/022 |
| T10 | Perte de service ou preuve | Outbox et retry, commit après validation durable, restauration DB/objects/keys | Crash/reprise et DR TS-010/029 |
| T11 | Abus du portail ou invitation | Jetons opaques, expiration, rate-limit, aucune PII par défaut | Tests auth et confidentialité TS-023/024 |
| T12 | Offline incohérent | Préautorisation liée à version, TTL, chiffrement local, révocation/revalidation | Coupures et rejeu TS-025 |
| T13 | Faux résultat biométrique | Modèles et seuils validés, données autorisées, contrôle humain, aucun rejet automatique | Protocole indépendant TS-026/027 |
| T14 | Collecte excessive ou réutilisation | Minimisation, base juridique, alternative, suppression/hold ; pas d'entraînement client par défaut | Revue juridique + test feature flag OFF TS-003/008 |
| T15 | Downgrade silencieux | Capacités et policy côté serveur, alternative explicitement autorisée/consentie | Licence expirée et fournisseur indisponible TS-015/021 |

## Registre de traitement provisoire
| Catégorie | Finalité proposée | Protection | Conservation |
|---|---|---|---|
| PDF/consentement/attribution | Exécution et preuve contractuelle | Accès tenant et objet, immutabilité et audit | Selon obligation contractuelle/légale à valider |
| Image manuscrite | Rendu sur document signé | Liée à une seule opération, pas de réutilisation | Selon politique documentaire |
| Séries temporelles/pression | Preuve dynamique ou comparaison autorisée | Chiffrement séparé, accès restreint, désactivées par défaut | Durée distincte, minimisée et validée |
| Templates biométriques | Vérification 1:1 après enrôlement autorisé | Séparation des clés, tenant, version et accès | Désenrôlement et purge selon base applicable |
| Logs techniques | Exploitation et sécurité | Identifiants minimisés, sans capture ni secret | Durée opérationnelle à valider |
| Données de recherche | Évaluation de la performance | Environnement distinct, données autorisées | Selon protocole approuvé |

Aucun délai arbitraire de rétention n'est imposé. Les images de signature restent des données personnelles lorsqu'elles identifient un individu ; l'étiquette non biométrique ne signifie pas absence d'obligation de protection. Documenter responsable/sous-traitant, finalité, base, nécessité/proportionnalité, droits, transfert, incident et conservation par tenant. Lois malgaches 2014-025 et 2014-038 : avis local et formalités CMIL à confirmer avant activation ; aucune promesse de valeur probante automatique. Vérifier aussi les conditions de traitement des fournisseurs externes.

## Gates de sécurité
- Tous les flags biométriques réels, enrôlement, export brut et entraînement OFF par défaut ; test serveur, pas seulement UI.
- Licences et droits Wacom commerciaux inconnus : Connect OFF. Le développement du contrat d'adaptateur avec données synthétiques n'exige pas une licence client ; SDK, matériel et distribution à valider séparément. Wacom précise que le SDK STU bas niveau fournit les événements individuels, contrairement au SDK Signature haut niveau.
- Pas d'activation SaaS partagé sans G1, pas de collecte sensible avant revue juridique, pas de revendication de conformité ni supériorité.
- TS-003 reste IN_PROGRESS. Acceptation : revue indépendante des menaces, registre validé par responsable/juriste, exigences testables et politique d'incident. Les décisions externes non résolues bloquent uniquement les traitements concernés.

Références vérifiées : [Wacom STU/Signature](https://developer-support.wacom.com/hc/en-us/articles/9354442487063-Differences-between-STU-and-Signature-SDKs), [événements stylet](https://developer-support.wacom.com/hc/en-us/articles/9354456160791-Can-I-access-pen-events-from-the-Signature-SDK), [OWASP Multi-Tenant](https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html), [WeasyPrint sécurité](https://doc.courtbouillon.org/weasyprint/stable/first_steps.html). Pour textes juridiques voir 06_REFERENCES_ADR.md ; pas de revue juridique réalisée ici.
