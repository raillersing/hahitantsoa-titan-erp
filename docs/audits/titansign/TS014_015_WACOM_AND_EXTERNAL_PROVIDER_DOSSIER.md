# Dossier de préparation technique — Matériel Wacom physique (TS-013/014/015) et second fournisseur de signature (TS-022)

- **Statut global :** **DÉSACTIVÉ / EN PRÉPARATION** (`is_physical_wacom_enabled() == False`, `is_external_provider_enabled() == False`, `is_experimental_biometrics_enabled() == False`, `is_saas_enabled() == False` dans `backend/apps/signatures/config.py`).
- **Règle Ergon-first :** Ce dossier est strictement non bloquant pour la livraison et la mise en service du socle interne Ergon (capture visuelle interne + import scan papier + revue indépendante). Aucun matériel non qualifié ni fournisseur externe réel ne peut être activé sans qualification physique/contractuelle et autorisation humaine écrite.

---

## 1. Préparation matérielle Wacom STU (TS-013 / TS-014 / TS-015)

### 1.1 Inventaire à fournir par le propriétaire avant qualification physique

| Élément | Statut actuel | Informations exactes attendues (sans clés ni secrets dans le dépôt) |
| --- | --- | --- |
| **Modèle exact de tablette** | À confirmer par le client | Référence matérielle exacte (ex. Wacom STU-430 / STU-540 / STU-541 — écran monochrome ou couleur, HID USB natif ou série virtuelle). |
| **SKU / numéro de référence commerciale** | À confirmer par le client | SKU exact figurant sur la facture / fiche constructeur (distingue les variantes USB HID vs RS-232/VCP et chiffrement embarqué). |
| **Pilotes OS** | À qualifier sur poste cible | Version exacte du pilote Wacom STU / HID pour le poste d'accueil (Windows 10/11 ou Linux/Raspberry Pi OS), politique d'installation sans privilèges permanents. |
| **Firmware embarqué** | À relever sur unité physique | Numéro de version firmware exact lu sur la tablette physique lors de l'inventaire initial. |
| **SDK Wacom** | À arbitrer (commercial vs HID natif) | Choix documenté entre : (a) transport HID natif sur le Bridge local `packages/titansign_bridge/` (sans SDK propriétaire redistribué) ou (b) Wacom Signature SDK / STU SDK commercial. |
| **Licence et droit d'usage ERP** | **BLOQUANT pour TS-015** | Contrat / licence commerciale expurgée précisant droit d'usage interne Ergon, nombre de postes, absence de redistribution publique interdite, et conditions de renouvellement. |
| **Compatibilité système** | À qualifier | Matrice poste client (OS, architecture x86_64/ARM64, navigateur Chromium/Edge, USB HID permissions / règles `udev` sous Linux). |

### 1.2 Architecture et installation du Bridge natif (`packages/titansign_bridge/`, PR `#999`)

Le socle logiciel déjà qualifié en mode synthétique (`87/87` tests Python 3.14 + `cryptography 51.0.1`, PR `#999` `1748b328`, CI `48910752978` + CI dédiée PR `#1004` `4ccb11e4`) impose les garanties suivantes :

1. **Écoute strictement locale (`127.0.0.1`) :** aucune exposition réseau LAN/WAN ; rejet systématique de tout `Origin` hors liste blanche ERP.
2. **Appairage cryptographique Ed25519 (`bridge_pairing.py`) :** paire de clés générée par poste, jeton d'appairage à usage unique et durée bornée, révocation immédiate par poste.
3. **Garde fail-closed (`DisabledPhysicalWacomAdapter` dans `synthetic_transport.py`) :** tout appel vers un périphérique physique échoue explicitement tant que le pilote qualifié et l'autorisation matérielle ne sont pas activés.
4. **Installation cible du Bridge sur poste d'accueil :**
   - Service utilisateur local (non-root sous Linux / service dédié à droits minimaux sous Windows), lancé au démarrage de la session d'accueil.
   - Fichier de configuration local hors dépôt Git (permissions `0600` / ACL utilisateur uniquement) contenant l'origine ERP autorisée et la clé publique d'appairage.
   - Vérification de santé locale (`/health` loopback) retournant exclusivement l'état d'appairage et le modèle connecté (jamais de données client ni de tracé).

### 1.3 Protocole de qualification physique (à exécuter dès réception de la tablette)

1. **Test 1 — Détection & identité matérielle :** branchement USB physique, lecture modèle/SKU/firmware, vérification déconnexion/reconnexion à chaud sans fuite de descripteur.
2. **Test 2 — Appairage et refus non autorisés :** appairage Ed25519 valide accepté ; requête depuis origine tierce, jeton expiré ou signature invalide refusée (401/403).
3. **Test 3 — Capture réelle et rendu visuel :** capture d'une signature complète sur la tablette, affichage fidèle dans le canvas ERP, comparaison de conformité avec le parseur backend `backend/apps/signatures/`.
4. **Test 4 — Annulation, révocation et nettoyage mémoire :** annulation matérielle (bouton Clear/Cancel ou touche `Escape`), révocation de consentement → effacement immédiat de l'écran tablette ET du canvas navigateur, zéro trame conservée.
5. **Test 5 — Coupure en cours de tracé :** débranchement USB ou redémarrage du Bridge pendant la capture → erreur explicite affichée à l'opérateur, aucune soumission partielle ni mutation métier ERP.
6. **Test 6 — Scellement documentaire & projection :** finalisation sur un dossier de test isolé → PDF signé stocké en privé, SHA-256 vérifié, projection DEC-009 idempotente.

### 1.4 Politique de confidentialité et interdiction biométrique (`TS-026/027`)

- **Biométrie expérimentale verrouillée OFF (`is_experimental_biometrics_enabled() == False`) :** la tablette Wacom en mode Ergon sert exclusivement à la **capture visuelle** d'une signature manuscrite avec consentement explicite.
- **Aucune donnée biométrique dynamique (vitesse, accélération, pression temporelle, comparaison IA/statistique)** ne doit être stockée, analysée ou présentée comme preuve biométrique sans :
  - avis juridique écrit et conformité CMIL / protection des données ;
  - information préalable explicite du signataire et alternative papier/visuelle sans pénalité ;
  - durée de conservation, chiffrement dédié et clôture formelle du gate **G6**.

### 1.5 Critères d'activation Wacom physique

L'activation de `is_physical_wacom_enabled()` exige cumulativement :
1. Fiche matérielle & licence expurgée validée par le propriétaire (`TS-002`).
2. Exécution intégrale et verte des 6 tests du protocole physique (§ 1.3) avec traces conservées.
3. Contre-revue technique indépendante de l'adaptateur matériel natif.
4. Décision humaine écrite d'activation par poste pilote (puis généralisation).

---

## 2. Second fournisseur de signature externe (TS-022 : DocuSign / signotec / Yousign)

### 2.1 Socle isolé déjà présent (`backend/apps/signatures/`)

- Sélection explicite par registre sans fallback silencieux (`provider_registry.py`, `provider_capabilities.py`).
- Réconciliation webhook authentifiée par HMAC (`connect_hmac.py`, `connect_reconciliation.py`), qualifiée uniquement en mode simulé/isolé (`0` appel réseau live).
- Verrou runtime : `is_external_provider_enabled() == False`.

### 2.2 Conditions techniques et commerciales requises avant toute activation

| Critère | Exigence minimale avant sandbox live puis production |
| --- | --- |
| **Statut juridique & valeur probante** | Définir le niveau requis (SES, AES ou QES / eIDAS / droit malgache applicable aux contrats Ergon) et valider le contrat DPA/sous-traitance avec le juriste. |
| **Modèle économique & quota** | Grille tarifaire par enveloppe/signature, coûts SMS/OTP, engagements volume, gestion des dépassements et alertes budgétaires. |
| **Authentification & secrets** | Clés API / OAuth / secret HMAC webhook stockés exclusivement dans le coffre / variables d'environnement serveur (jamais dans le dépôt ni les logs). |
| **Intégrité et souveraineté des preuves** | Téléchargement systématique du PDF scellé + dossier de preuve fournisseur dans le stockage privé ERP, vérification SHA-256 et `verify_pdf_pades_strict` (pyHanko hors-ligne contre ancres de confiance épinglées) avant toute projection ERP. |
| **Résilience & idempotence** | Webhook HMAC vérifié en temps constant, anti-rejeu sur `provider_event_id`, réconciliation idempotente dans `titansign_finalization_outbox`, zéro double projection ni double paiement en cas de redelivery. |
| **Qualification sandbox isolée** | Scénario complet sur compte sandbox fournisseur distinct (émission → signature distante → callback HMAC → téléchargement PDF signé → vérification PAdES → refus document altéré → expiration/annulation), puis autorisation humaine explicite. |

---

## 3. Résumé des verrous maintenus OFF

| Capacité | Verrou code (`config.py`) | Statut |
| --- | --- | --- |
| Activation globale TitanSign | `TITANSIGN_ENABLED = False` par défaut | **OFF par défaut** (activable uniquement en recette isolée puis décision humaine) |
| Matériel Wacom physique | `is_physical_wacom_enabled() -> False` | **VERROUILLÉ OFF** |
| Fournisseurs externes réels | `is_external_provider_enabled() -> False` | **VERROUILLÉ OFF** |
| Biométrie expérimentale (`TS-026/027`) | `is_experimental_biometrics_enabled() -> False` | **VERROUILLÉ OFF** |
| Multi-tenant SaaS (`TS-028/030/031`) | `is_saas_enabled() -> False` | **VERROUILLÉ OFF** |
