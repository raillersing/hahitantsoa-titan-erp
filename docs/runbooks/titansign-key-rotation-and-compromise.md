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

1. **Séquestre préalable obligatoire** : générer la nouvelle graine `ergon_local_v2` hors dépôt (`openssl rand -hex 32`), construire le nouveau JSON conservant `ergon_local_v1` en `"decrypt_only"` avec sa graine **exactement inchangée**, puis créer et vérifier (SHA-256 + essai de déchiffrement) une archive de séquestre chiffrée hors ligne avant déploiement.
2. **Déploiement contrôlé** : remplacer `TITANSIGN_EVIDENCE_WRAPPING_KEY` (si premier passage en multi-versions) par `TITANSIGN_EVIDENCE_KEYRING_JSON` + `TITANSIGN_EVIDENCE_ACTIVE_KEY_REF="ergon_local_v2"` dans `/etc/ergon-erp/ergon.env` (`chmod 0600`), puis redémarrer les workers Django.
3. **Continuité des dossiers en cours** : une demande dont l'opérateur a signé sous `ergon_local_v1` avant bascule peut recevoir la capture client sous `ergon_local_v2` puis être finalisée sans erreur (`finalize_native_signature_request` déchiffre chaque enveloppe via son `key_ref` autorisé en base).
4. **Vérification post-bascule** : confirmer la création d'une preuve `ergon_local_v2` et le déchiffrement intact d'une preuve historique `ergon_local_v1`.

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
