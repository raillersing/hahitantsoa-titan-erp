# Runbook — Keyring local versionné TitanSign, rotation forward-only et gestion de compromission

Date : 2026-12-15
Périmètre : Coffre de preuves TitanSign (`backend/apps/signatures/local_keyring.py`, `evidence_keys.py`, `evidence_crypto.py`).
Statut : **Qualifié sur clés synthétiques en PostgreSQL isolé — zéro appel KMS externe, zéro clé de production dans le dépôt.**

---

## 1. Principes d'architecture immuables

1. **Format d'enveloppe préservé (`titansign-envelope-v1`)** : chaque preuve est chiffrée avec une DEK AES-256-GCM aléatoire enveloppée en RFC 3394 (`AES-256-KW`), avec `key_ref` authentifié dans l'AAD.
2. **Append-only strict** : les lignes `SignatureEvidenceRecord` et `SignatureEvidenceEnvelope` ne sont **jamais modifiées ni ré-enveloppées en place** ; les triggers PostgreSQL append-only ne sont **jamais désactivés**.
3. **Sélection serveur uniquement** : seul le serveur sélectionne la clé `ACTIVE` pour les nouvelles preuves. Aucun client ne peut demander une ancienne référence `DECRYPT_ONLY` pour produire une nouvelle preuve.
4. **Règle fail-closed** :
   - Exactement **une** version `active` requise.
   - Refus si 0 ou ≥ 2 clés `active`, si `TITANSIGN_EVIDENCE_ACTIVE_KEY_REF` ne correspond pas, si une référence est inconnue, si une graine fait < 32 caractères, si deux références partagent la même graine, ou si `TITANSIGN_EVIDENCE_KEYRING_JSON` et `TITANSIGN_EVIDENCE_WRAPPING_KEY` sont configurés simultanément (ambiguïté refusée).

---

## 2. Configuration hors dépôt (`/etc/ergon-erp/ergon.env`, `chmod 0600`)

### Mode mono-graine historique (rétrocompatible)

```dotenv
TITANSIGN_EVIDENCE_WRAPPING_KEY="<graine-v1-haute-entropie-64-hex>"
```

Équivaut à un keyring contenant uniquement `ergon_local_v1` en état `active`.

### Mode keyring multi-versions (recommandé avant toute rotation)

Vider `TITANSIGN_EVIDENCE_WRAPPING_KEY` et configurer exclusivement :

```dotenv
TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="ergon_local_v2"
TITANSIGN_EVIDENCE_KEYRING_JSON='{"ergon_local_v1":{"state":"decrypt_only","seed":"<graine-v1-conservee>"},"ergon_local_v2":{"state":"active","seed":"<nouvelle-graine-v2>"}}'
```

---

## 3. Procédure de rotation planifiée (`forward-only`)

Exécuter strictement dans l'ordre suivant (aucune manipulation de clé de production dans le dépôt Git) :

1. **Séquestre préalable de toutes les versions nécessaires** :
   - Vérifier que la graine active sortante (`ergon_local_v1`) et toutes les anciennes versions `decrypt_only` déjà présentes disposent d'un séquestre chiffré hors ligne intact et vérifié (SHA-256 + test de déchiffrement en environnement isolé).
   - Générer la nouvelle graine `ergon_local_v2` hors dépôt (`openssl rand -hex 32`), assembler le nouveau JSON conservant `ergon_local_v1` en `"decrypt_only"` avec sa graine **exactement inchangée** et `ergon_local_v2` en `"active"`.
   - Créer et vérifier (SHA-256 + essai de déchiffrement isolé) le nouveau séquestre chiffré hors ligne contenant l'ensemble des versions (`v1` + `v2`) **avant** toute modification de l'environnement cible.
2. **Arrêt ou drainage des anciens processus producteurs de preuves** :
   - Mettre en maintenance / drainer les workers Django HTTP et les tâches `process_titansign_outbox` qui produisent de nouvelles enveloppes de preuves afin d'éviter toute fenêtre prolongée de configuration mixte entre workers.
   - Si une capture est en cours entre deux étapes (opérateur signé en `v1`, client en attente), aucune perte n'est à craindre : la preuve `v1` déjà commitée reste lisible après transition.
3. **Transition contrôlée vers la nouvelle clé active** :
   - Mettre à jour `/etc/ergon-erp/ergon.env` (`chmod 0600`, propriétaire `root:ergon`) en vidant `TITANSIGN_EVIDENCE_WRAPPING_KEY` (un seul mode autorisé — toute double configuration échoue fail-closed) et en positionnant simultanément :
     - `TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="ergon_local_v2"`
     - `TITANSIGN_EVIDENCE_KEYRING_JSON='{"ergon_local_v1":{"state":"decrypt_only","seed":"..."},"ergon_local_v2":{"state":"active","seed":"..."}}'`
   - Valider la syntaxe et les contraintes fail-closed (1 seule clé `active`, pas de graine dupliquée, pas de clé JSON dupliquée, cohérence avec `TITANSIGN_EVIDENCE_ACTIVE_KEY_REF`) avant reprise du trafic.
4. **Redémarrage avec une configuration cohérente** :
   - Redémarrer l'ensemble des workers applicatifs Django et workers outbox avec le même `/etc/ergon-erp/ergon.env` et vérifier `/healthz/` (`200`) et `/readyz/` (`200`).
   - Reprendre les éventuels événements en attente via `manage.py process_titansign_outbox --actor-id <id>`.
5. **Vérification post-bascule (lecture V1 et production V2)** :
   - Vérifier la **lecture et le déchiffrement intacts** d'au moins une preuve historique `ergon_local_v1` (sans aucune altération des lignes append-only).
   - Vérifier la **production** d'une nouvelle preuve chiffrée sous `key_ref = "ergon_local_v2"` (sur dossier de test dédié ou premier flux contrôlé) et son déchiffrement immédiat.
   - Confirmer la continuité d'une session en vol si applicable (opérateur en `v1` + client en `v2` → finalisation réussie).
6. **Procédure de reprise en cas d'échec** :
   - **Échec au démarrage (fail-closed `signature_evidence_key_unavailable`)** : aucune nouvelle preuve `v2` n'a été écrite ; restaurer immédiatement le fichier `/etc/ergon-erp/ergon.env` antérieur vérifié (conservant `v1` actif), redémarrer les workers et diagnostiquer la configuration JSON en environnement isolé.
   - **Échec de lecture d'une preuve historique `v1` après démarrage** : ne **jamais** modifier ni ré-envelopper les lignes `titansign` ; passer temporairement `TITANSIGN_ENABLED=false` (arrêt fonctionnel immédiat), comparer la graine `ergon_local_v1` configurée contre le séquestre chiffré hors ligne vérifié, corriger la graine `v1` en conservant `v2` si des preuves `v2` ont déjà été produites, puis redémarrer et revérifier lecture `v1` + lecture/écriture `v2`.
   - **Ne jamais supprimer une clé déjà utilisée (`v1` ou `v2`)** du keyring tant que des enveloppes référençant son `key_ref` existent en base.

---

## 4. Procédure de gestion d'une clé compromise (CRITIQUE)

> **Avertissement fondamental** : **conserver une clé en état `DECRYPT_ONLY` N'EST PAS une révocation cryptographique d'une clé déjà compromise.** Toute personne ayant exfiltré la graine `ergon_local_v1` peut toujours déchiffrer hors ligne les enveloppes déjà copiées qui ont été enveloppées avec `ergon_local_v1`.

En cas de suspicion ou preuve de compromission d'une graine `K_comp` (ex. `ergon_local_v1`) :

1. **Containment immédiat (< 15 min)** :
   - Générer une nouvelle graine saine `ergon_local_v2` dans un secret neuf hors dépôt et basculer immédiatement `ACTIVE` vers `ergon_local_v2` afin qu'**aucune nouvelle preuve** ne soit chiffrée avec `K_comp`.
   - Bloquer l'accès à l'environnement compromis et tourner simultanément `DJANGO_SECRET_KEY`, les mots de passe PostgreSQL/Redis et les sessions actives.
2. **Arbitrage `DECRYPT_ONLY` vs `REVOKED` (décision propriétaire + juriste)** :
   - Passer `K_comp` à **`"revoked"`** bloque **immédiatement tout déchiffrement applicatif** des enveloppes `K_comp` (`signature_evidence_key_unavailable`).
   - Avant de passer `K_comp` à `"revoked"`, réaliser si autorisé une exportation/vérification juridique scellée des preuves historiques affectées et archiver le séquestre chiffré hors ligne sous double contrôle.
   - **Ne jamais modifier ni supprimer les lignes append-only** dans `titansign` ; consigner l'incident dans le journal d'audit.
3. **Inventaire forensique et remédiation métier** :
   - Identifier l'ensemble des `SignatureEvidenceEnvelope` référençant `key_ref = K_comp` (`SELECT record_id AS session_id, key_ref FROM titansign.signatures_signatureevidenceenvelope WHERE key_ref = ...`).
   - Évaluer l'impact confidentialité/intégrité (notification CMIL / parties concernées si exfiltration avérée ; re-signature contractuelle si intégrité contestable).
   - Préparer la migration vers un **KMS/HSM externe** (`EvidenceKeyProvider` sans export de KEK brute) si le niveau de menace l'exige.
