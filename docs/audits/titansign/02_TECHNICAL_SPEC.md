# 02 — Spécification technique initiale (à figer TS-001)

## Contrats et invariants

1. DocumentRevision référence DocumentInstance existante, numéro monotone par instance/tenant, sha256 des octets PDF effectivement présentés, taille, type, stockage immuable, template/policy version, provenance. Une édition ne remplace jamais une révision gelée ; invalidation d'une demande ouverte explicite et auditée ; nouvelle version ou avenant conformément au métier. Aucun ré-enregistrement d'une image de signature client.
2. SignatureRequest fige révision, policy, participants et capacités requises. Participants : personne, qualité (client/représentant/interne), méthode d'identification, rôle et ordre ; distinguer operator_id de signer_ref. Rattachement tenant contrôlé partout. Un reçu de capture n'est pas un contrat finalisé.
3. SignatureSession : UUID + challenge aléatoire, lié tenant/request/revision/participant/provider/capabilities, expiration, nonce unique consommé atomiquement, état, idempotency key. Le serveur vérifie le document et les autorisations avant et après capture. Ne pas faire confiance à un score, une identité ou un timestamp fourni par JS. Aucun rejeu ; aucun bypass par admin.
4. SignatureRecord : méthode, empreintes, provider/version, référence preuve, validation, signature consentie, source temps ; écriture append-only. EvidenceManifest canonique versionné (encodage déterministe, hash hors champ digest, taille et algorithme), chaîné et scellé par clé de service ; signature cryptographique séparée de la signature manuscrite.
5. Event outbox atomique avec état final, consommateur idempotent ; projections métier via services existants après politique satisfaite et artefact durable vérifié. Échec PDF ne confirme rien. Transactions DB et object store : écritures temporaires, hash/relecture, commit DB puis cleanup compensatoire des orphelins ; pas d'écrasement, retry idempotent.
6. Aucun downgrade automatique. Méthode non disponible : réévaluer politique, consentement et autorisation ; annuler session ancienne.

## Modèle et contraintes (noms proposés)
| Entité | Champs/relations minimaux |
|---|---|
| Tenant, Membership, Entitlement | tenant UUID, user, rôle, statut, feature/quota, période ; unicité membership active |
| ProviderConfiguration | tenant, provider, version, état, capabilities, secret_ref, external account, licence validée ; aucun secret en clair |
| DocumentRevision / SignatureField | tenant, instance, rev, hash, storage, pages ; zones page, coordonnées normalisées, rôle, taille ; vérification dans limites PDF |
| SignaturePolicyVersion | tenant, scope/type, version, méthode minimale, rôles, ordre, alternatives, expiration, consent version |
| Request / Participant / Session | références ci-dessus ; transitions atomiques, unicité challenge, idempotency et participant requis |
| SignatureRecord / Consent | participant, session, version PDF, provider, méthode, proof id, consent text digest/locale/time, actor vs signer |
| EvidenceArtifact / Manifest | tenant, type, object key aléatoire, hash, taille, key ref, retention, provenance ; accès séparé |
| Device | tenant, device type, adapter/version, enrollment status, capabilities ; pas de confiance fondée sur un numéro série seul |
| WebhookEvent / Outbox / UsageEvent | tenant, provider/event id unique, payload digest, statut, retry, compteur facturable dédupliqué |
| BiometricEnrollment / Template / Verification | tenant, sujet, base juridique, template chiffré, version algorithme, qualité, score/seuil, résultat, revue humaine |
| RetentionPolicy / LegalHold | catégorie, durée justifiée, purge, preuve de purge, exception légale autorisée |

Postgres contraintes de relations tenant (FK composite ou mécanisme équivalent validé) + ORM scope obligatoire + RLS en défense complémentaire. Tester rôle non owner sans BYPASSRLS, jobs/admin, pooling et migrations. Ne jamais prendre tenant_id d'un header non authentifié. Si isolation ERP impossible dans le lot autorisé, arrêter SaaS partagé ; pilote single-tenant isolé seulement après approbation.

## États
Request DRAFT → READY → IN_PROGRESS / PARTIALLY_SIGNED → FINALIZING → COMPLETED. DECLINED/CANCELLED/EXPIRED/FAILED suivant transitions explicites. FINALIZING récupérable, COMPLETED terminal ; contestation/révocation enregistrée séparément. Session CREATED → ACTIVE → CONSUMED ou CANCELLED/EXPIRED/FAILED. Un participant ne signe qu'une fois par demande sauf renouvellement explicite de session non consommée. Séparer état document (prepared/generated/issued/voided), état signature et état métier.

## API v1 (propositions ; OpenAPI et conventions ERP obligatoires)
| Méthode | Route sous /api/v1 | Règle |
|---|---|---|
| GET | signatures/providers/, signatures/devices/ | capacités effectives + entitlement |
| GET/POST | signatures/policies/ | droits de lecture/admin distincts, version immuable |
| POST | signatures/requests/ | révision et participants validés |
| GET | signatures/requests/{id}/ | scope tenant et objet |
| POST | signatures/requests/{id}/prepare/, cancel/, invite/ | transitions, idempotence |
| POST | signatures/sessions/ | challenge court, politique et identité |
| POST | signatures/sessions/{id}/complete/, cancel/ | contrôle challenge, digest, limites taille, consommation atomique |
| POST | signatures/requests/{id}/finalize/ | serveur autorisé seulement, preuves durables |
| GET | signatures/requests/{id}/document/, evidence/ | accès distinct ; biométrie jamais en téléchargement ordinaire |
| POST | signatures/verify/ | rapport à dimensions indépendantes |
| POST | signatures/webhooks/{provider}/ | auth fournisseur, tenant/account mapping, déduplication et réconciliation |
| GET/POST | integrations/signatures/ et {provider}/configure/, test/ | admin tenant, aucun secret exposé |

Erreurs stables : document_revision_locked, document_revision_changed, signature_session_expired, signature_session_already_consumed, signature_policy_not_satisfied, signature_provider_not_entitled, signature_device_disconnected, signature_capture_invalid, signature_consent_required, biometric_processing_not_authorized, signature_evidence_integrity_failed. 401/403/404 selon convention d'accès ; 409 conflits et 400 validation, jamais stack trace. Limites payload/points/temps/format, quotas et rate limiting ; contrat exact de chaque endpoint dans sa PR.

## Native Capture & Device Bridge
- Pointer Events : capture locale à la cadence du navigateur, pointercapture, pointercancel, resize/orientation, touch-action, un seul signataire/pointeur actif, accessibilité, effacer/annuler/revoir, stockage transitoire minimal. Sans autorisation biométrique ne conserver que rendu visuel et preuves non dynamiques ; ne pas envoyer les séries temporelles. Pression simulée/valeur par défaut du navigateur non assimilée à mesure capteur.
- Capture v1 : session_id, doc_sha256, device capabilities/adapter version, units/range, monotonic time source, stroke boundaries, ordered x/y/t/pressure/tilt facultatifs, raw vs derived séparés, missing flags, quality report, hash déterministe. Limiter valeurs non finies, incohérences de temps, points et taille ; origin timestamps non fiables pour horodatage légal. Aucun export ISO revendiqué avant tests.
- STU adapter : accès bas niveau officiel, modèle/OS/firmware/driver identifiés, capacités et statut, ouverture/fermeture, capture, déconnexion, nettoyage tampon. Prototype mock isolé puis recette physique. Conditions de redistribution vérifiées. Pas d'extraction des données FSS par rétro-ingénierie.
- Bridge local : première plateforme selon équipement réel ; loopback uniquement, aucune commande arbitraire, processus non privilégié, appairage par challenge court lié au document et à l'origine exacte, contrôle Origin/Host contre DNS rebinding et CSRF, permissions device, version de protocole, binaire signé/update signé, journal sans payload, fermeture et révocation. Test navigateur et OS réel. WebHID uniquement si disponible et autorisé (pas une garantie multi-OS). Pas de port public, ni secret permanent dans JS.

## Connect
Contrats distincts CaptureProvider, VerificationProvider, RemoteSigningProvider, TrustProvider ; manifest versionné avec capabilities, licenceMode, modes de preuves et support offline. Provider registry côté serveur allowlist, pas de plugin arbitraire. Adapters mock de contrat en CI et intégrations sandbox séparées.
- Wacom commercial : identifier SKU/SDK/licence/plateforme, autorisation SaaS BYOL, volume/domaines, redistribution et expiration. API JS/Windows/SigCaptX/Sign Pro uniquement selon licence. Conserver preuve originale et rendu, vérifier liaison au document si API l'expose, état de validation explicite, pas de prétention biométrique sans preuve. Wacom Native STU et Wacom Commercial sont deux providers distincts.
- signotec : API/Web et matériel réellement disponibles ; capture et preuves selon contrat, droits de distribution et tests. 
- DocuSign : OAuth state/PKCE selon flux, credentials coffre, compte externe lié tenant, webhook HMAC sur corps brut, événement unique, récupération état/documents via API authentifiée, événements hors ordre, annulation et Go-Live. Pas de finalisation sur un webhook seul. Ne jamais envoyer une donnée biométrique à ce fournisseur par défaut.
- Marketplace : configuration en admin, test, désactivation/expiration, quotas par méthode, choix manuel ou policy, historique inaltérable. Secret côté client seulement si exigé/autorisé par SDK, expliciter exposition ; aucun secret multi-tenant dans bundle.

## Trust, sécurité et conformité
SHA-256 des octets originaux et final séparément ; crypto éprouvée AES-GCM par enveloppe, nonce unique par clé, AAD tenant/revision/artifact, version key, rotation, séparation sauvegardes et KMS ; tests de corruption et révocation. Logs/metrics sans signature/secret/PII. Auth renforcée pour déchiffrement et export exceptionnel, accès break-glass justifié/audité, limitation de rétention, purge et legal hold. Chiffrement n'est pas anonymisation.
Rendu WeasyPrint isolé, allowlist ressources locales approuvées, blocage file/network arbitraires, limites temps/mémoire/taille, sanitisation HTML/CSS, CSP/iframe sandbox, tests SSRF et fuite fichier, vérification dépendances vulnérables. PDF original exact présenté au signataire, rendu des zones déterministe et validé, revisions incrémentales si scellement multiple ; pyHanko candidat, certificat entreprise ≠ identité personnelle client. TSA si nécessaire ; verifier indépendamment profil PAdES/chaîne/révocation/horodatage. Portail public opaque rate-limited, aucune fuite de PII ni existence via identifiants devinables ; QR seul n'est pas une preuve. Export preuve privilégié, manifest vérifiable sans accès biométrique.
Juridique Madagascar : loi 2014-025 et 2014-038 ; juriste et formalités CMIL à vérifier avant données dynamiques. Rôles responsable/sous-traitant, finalité, base, alternative, durée, droit d'accès, transfert international, purge et contestation. Biométrie, enrôlement, IA et export bruts désactivés par défaut. Aucun entraînement sur données clients sans cadre distinct.

## Métiers et UX
- Conserver DocumentInstance et routes existantes, ajouter actions dans DocumentsHubPage, aperçu PDF réel, réservation/Hahitantsoa/logistique. Pas de simplification des écrans validés. Preview et consentement sur version gelée, sélection provider autorisé, statut de connexion, effacer/recommencer, confirmation et téléchargement ; mobile, clavier, FR, accessibilité, erreurs.
- Contrats : respecter DEC-009 (signature admissible du contrat exact et non expiré avant enregistrement du versement de réservation ; versement contractuel reçu puis revalidation de disponibilité et confirmation). La preuve électronique doit être validée côté serveur ; le papier déclaré reste un parcours distinct selon politique. Une capture seule, une exception de passation, un callback ou une session hors connexion non synchronisée ne débloquent jamais un paiement. Revalider valid_until, version et statut dans la transaction métier. Ne pas confondre le contrat expiré avec un contrat valablement signé ; appliquer les règles existantes d'expiration lors du paiement. Ne pas changer le libellé Hahitantsoa « versement contractuel ». Projections historiques contract_signed_at/by (opérateur) renseignées uniquement par service métier après résultat admissible. Pas de backfill biométrique. Avenant distinct et ancienne version conservée.
- Logistique : RECEIVED ou EXCEPTION selon droits/motif ; ne pas traiter exception comme une signature. Retour et passation reliés aux documents réellement concernés.
- Matrice à valider avec A/B : contrats et avenants parties habilitées, proforma acceptation configurable, BL/retour parties opérationnelles, préparation/sortie approbateur, décharge/règlement client, facture/reçu/remboursement/commande/casse selon procédure. Ne pas rendre toutes les signatures obligatoires indistinctement.

## Offline et remote
Remote : lien à entropie suffisante, token hashé, expiration/usage limité, réauthentification adaptée au risque, révocation, consentement et version gelée, rate-limit, aucun PII URL ; pas d'email/SMS en tests réels. Offline : ticket préautorisé signé lié tenant/revision/participant/device/capacité/expiration ; stockage chiffré local et TTL, challenge consommé au retour, serveur revalide revocation/policy ; pas de confirmation avant sync. Heure locale distincte de l'heure serveur et TSA. Pas de biométrie offline si le stockage/contrôle matériel n'est pas validé.
