# Préparation d’acceptation G0 et TS-002

Document de travail pour décision. Les identifiants ADR ci-dessous renvoient aux propositions de 06_REFERENCES_ADR, indépendamment des numéros de lots. Les ADR déjà acceptés, DEC-009, la séparation Titan/Hahitantsoa, le versionnement SYNC, les quatre modes et le périmètre mono-entreprise Ergon restent applicables.

| ID proposé | Décision et règle applicable | Alternative et risque | Recommandation et acceptation | Dépendance |
|---|---|---|---|---|
| TS-001 | Conserver le monolithe modulaire, ADR-002 | Service distribué, transactions et maintenance supplémentaires | Appliquer l’ADR accepté, sans nouvel arbitrage | Socle |
| TS-002, TS-007, TS-014 | Séparer capture, fournisseur et format de preuve, ADR-007/009 | Format propriétaire unique ou repli silencieux, perte de preuve et de portabilité | Approuver l’interface de capacités, versionner les digests, tester les refus de substitution et de downgrade | Natif, Wacom, fournisseur |
| TS-003, TS-004, TS-013 | Lier preuve et identité à la révision immuable, appliquer DEC-006/009 et SYNC | Marqueur seul, modification du PDF ou réutilisation d’une preuve | Accepter le contrat exact de preuve, séparer opérateur et signataire, vérifier historique et signature avant versement sur les deux volets | G2, G4 |
| TS-005 | Isoler les preuves par entreprise en conservant l’ERP Ergon mono-entreprise, ADR-011 | Filtre frontend ou migration prématurée de tous les domaines | Valider les frontières et le rôle applicatif, tester les refus inter-tenant et la reprise | G1, SaaS dérivé |
| TS-006 | Coffre privé et politique de conservation, ADR-007 | Exposer les octets sensibles en fiche ou détruire par défaut | Valider KMS et restaurabilité côté exploitation. Décision juridique distincte pour conservation, alternative et gel légal. Aucune purge sur la base du seul calcul d’éligibilité | Vault, G5 |
| TS-008, TS-012 | Bridge local contrôlé et droits SDK vérifiés | Port exposé ou licence de redistribution supposée | Démontrer sécurité de transport, procédure d’installation et droits par écrit | G3, Wacom |
| TS-009 | Scellement et vérification indépendants de la capture | Assimiler le dessin ou un hash à une signature cryptographique | Qualifier le document final, l’horodatage et la vérification après restauration | G5 |
| TS-010 | Hors ligne préautorisé et réconciliation avant écriture opérationnelle, DEC-009 | Confirmation hors ligne sans disponibilité ni contrôle du rejeu | Conserver idempotence et vérité serveur, recette en déconnexion et après reprise | G5, offline |
| TS-011 | Recherche biométrique isolée | Données réelles sans décision ou comparaison non étalonnée | Exiger validation juridique, données autorisées, jeu indépendant et contrôle humain | G6 |
| TS-015 | API partenaire après stabilisation des contrats | Publication prématurée d’un contrat instable | Valider versionnement et support avant ouverture | G7 |

Le propriétaire accepte le périmètre fonctionnel et les choix produit résiduels. Le référent juridique décide des conditions de traitement et de conservation. Une revue indépendante habilitée et la fusion humaine restent des transitions GitHub distinctes.

## Contrat de montage du candidat #982

- **AppConfig et migrations** : enregistrer l’application dans un environnement isolé seulement après les gates applicables. Vérifier le plan, le propriétaire du schéma et les grants d’un rôle applicatif non propriétaire. Pour 0002, prouver installation sur 0001 et mise à niveau, rollback sur échec et reprise en avant. Préserver les preuves et les triggers, sans réversion destructive.
- **Transport** : monter explicitement les vues de capture employé derrière le périmètre et les permissions serveur existants. Vérifier authentification, CSRF, rattachement de l’opérateur et du tenant, puis lecture privée du PDF exact. Aucun branchement production dans le lot préparatoire.
- **Émission et digest** : adopter explicitement le digest versionné côté émetteur avant session. Vérifier même demande, même révision, même politique et même document en émission, capture et finalisation. Les anciens digests opaques conservent leur sens. Tester divergence, replay, concurrence et rollback.
- **Outbox** : conserver la transaction preuve–finalisation–événement. Réutiliser le store et sa lecture concurrente avant d’ajouter ordonnanceur ou consommateur. Le worker doit reprendre après crash, dédupliquer avec une clé stable, distinguer retry et échec terminal, réconcilier les événements et publier uniquement des métriques sans données de preuve. Tester crash avant/après validation, concurrence et absence de double projection. Aucun worker ni callback externe activé.

## Orientations de consolidation à accepter

- **Politique résolue par le serveur**. L’émetteur autorisé résout entreprise, activité, document, révision et rôles avant de créer la demande. Le mode demandé doit être permis par la politique. La demande et la session réutilisent le snapshot exact et le digest de #982. Un changement de politique s’applique aux nouvelles émissions. Une demande en cours conserve son snapshot ou est explicitement annulée. Le propriétaire doit valider la matrice initiale document, activité, mode et rôle ainsi que le traitement des demandes en cours.
- **Outbox PostgreSQL et livraison au moins une fois**. Conserver l’identifiant d’événement stable et une déduplication persistante côté consommateur. L’écriture métier et son marqueur doivent partager la transaction. La présence de Redis pour la disponibilité ERP ne démontre pas l’existence d’un worker Celery. Aucun réglage Celery, import Celery ou lancement de worker identifié sur #982 et #983. Recommander un consommateur PostgreSQL isolé pour les projections locales. Décider séparément du transport si une livraison à un processus externe est requise.
- **Activation progressive**. Ergon reste le périmètre initial et le SaaS commercial un dérivé ultérieur. Les quatre modes, les preuves historiques et les révisions sont conservés. Qualifier d’abord le montage isolé, puis demander la décision explicite d’activation et les revues GitHub. Les preuves Wacom, les droits SDK et la décision juridique sur la biométrie restent distincts.

### Décisions acquises et validations restantes

Le propriétaire a accepté l’identité fondée sur les UUID de proposition et de document sous réserve de validation technique, le service commun pour quatre modes, la conservation du snapshot sauf annulation explicite, la projection PostgreSQL-first et la recette runtime isolée derrière ses gates. L’orientation de coordination a également été acceptée. [Décision du propriétaire](https://github.com/raillersing/hahitantsoa-titan-erp/issues/975#issuecomment-7558382827). La matrice fonctionnelle A/B par type, rôle et activité, les droits SDK, la qualification matérielle et l’autorisation juridique restent des sujets distincts. Aucune attribution ERP/SYNC ni clôture de G0 n’est déduite de ces décisions.

## Arbitrages fonctionnels A/B qui conditionnent l’émetteur

| Décision | Recommandation |
|---|---|
| Signataires, ordre et modes pour contrats et avenants Titan et Hahitantsoa | Figer la matrice par type de document et activité avec les parties habilitées et les zones validées. Chaque avenant porte sa propre demande. Conserver les quatre modes au niveau produit et n’autoriser que ceux validés pour le rôle et le document. |
| Signature des autres documents | Décider explicitement si l’acceptation du proforma est requise, qui signe BL et retour, qui approuve préparation et sortie, et qui accepte décharge et règlement. Conserver les procédures actuelles pour factures, reçus, remboursements, commandes et casse tant que leur politique n’est pas acceptée. |
| Modification de politique pendant une demande ouverte | Figer la version pour la demande en cours. Prévoir une annulation explicite et auditée si le changement doit s’appliquer immédiatement. Conserver DEC-009 et le lien à la révision exacte. |

Le serveur résout la politique. PostgreSQL est la cible des projections internes. Un transport externe reste facultatif. Ces orientations restent au stade de proposition pour les ADR qui exigent une acceptation formelle. Le montage de qualification reste séparé d’une activation Ergon ou SaaS.

## Qualification Wacom

Références candidates de 04_VALIDATION : STU-430 et STU-540, STU-541 à qualifier séparément. Device Kit/STU bas niveau et SDK Signature commercial répondent à des périmètres distincts. Les références SDK JS, Windows, SigCaptX ou Sign Pro dans 02_TECHNICAL_SPEC sont des possibilités, pas une sélection ni des droits acquis.

| Matrice | Contrôles | Preuve attendue |
|---|---|---|
| STU-430 / STU-540 / STU-541, chaque SKU séparément | OS, navigateur, firmware, driver, SDK et version, transport direct ou bridge, connexion, abandon, déconnexion et reconnexion | Essai physique avec versions et verdict par tuple |
| Capture synthétique | Tracé, pertes d’événements, ordre, états d’erreur, reprise, latence, séparation des sessions et absence de logs sensibles | Tests automatisés. Pression et temps physiques restent à mesurer |
| SDK commercial | SKU et canal de distribution, modèle de licence et BYOL, plateformes et volumes, durée, droit ERP/SaaS et redistribution | Document fournisseur expurgé et validation humaine |
| Biométrie | Nature exacte des données, consentement et alternative, accès, conservation et suppression | Décision juridique avant toute donnée réelle |

Informations minimales à demander : modèle/SKU exact et matériel disponible, OS/navigateur et firmware envisagés, produit/version SDK et accès d’évaluation, droits d’usage/redistribution écrits, opérateur et créneau de recette physique. Aucune preuve physique ou de redistribution acquise.

### Préflight SDK sur poste de qualification

- **STU USB**. Utiliser un SKU et un firmware identifiés. Vérifier au poste, sur origine HTTPS de recette, WebAssembly et WebHID avant d’essayer le SDK JavaScript v3. Tester le refus d’autorisation du périphérique, la déconnexion et la reprise sans changement silencieux de mode. L’utilisation du SDK JavaScript exige une licence valide. [Wacom SDK JavaScript](https://developer-docs.wacom.com/docs/sdk-for-signature/javascript/overview/) · [Licences](https://developer-docs.wacom.com/docs/sdk-for-signature/licensing/)
- **STU distant**. Traiter STU-430V, STU-540 en mode série et STU-541 comme des configurations distinctes. Vérifier le chemin exact du périphérique sur le poste avant la recette. Le STU-541 utilise TLS et ne prend pas en charge le mode série. [Wacom STU SDK](https://developer-docs.wacom.com/docs/stu-sdk/overview/)
- **SDK de bas niveau**. Le Device Kit propose un accès STU Windows et Linux sous accord de licence. Vérifier séparément les droits de redistribution du binaire retenu avant toute distribution ERP ou SaaS. [Wacom Device Kit](https://developer-docs.wacom.com/docs/overview/device-kit/overview/)

Preuves à relever sans exporter de capture biométrique ni de clé de licence : SKU, firmware, versions OS et navigateur, SDK, transport, résultats connexion/annulation/reprise et référence écrite aux droits applicables. Statut matériel **NOT RUN**.
