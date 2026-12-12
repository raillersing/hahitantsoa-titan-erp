# Évaluation technique TS-023 (`pyHanko`), qualification restauration isolée TS-029 & décisions en attente

Date : `2026-12-12` — Environnement isolé éphémère Docker (Python `3.14.10`, PostgreSQL `17.10`, zéro certificat/secret réel, zéro impact production).

---

## 1. Évaluation technique `pyHanko` (TS-023 — certificats de test synthétiques)

- **Versions évaluées** : `pyhanko 0.38.2`, `pyhanko-certvalidator 0.33.1`, `cryptography 51.0.1`, `pypdf 6.21.4`.
- **Protocole** : génération en mémoire d'une CA de test RSA-2048 éphémère auto-signée, signature incrémentale d'un PDF synthétique (`IncrementalPdfFileWriter` + `SimpleSigner`), puis vérification cryptographique (`validate_pdf_signature`) sur 3 cas :
  1. **PDF signé valide + racine de confiance fournie** : `intact=True`, `valid=True`, `trusted=True`, `bottom_line=True` → **PASS**.
  2. **PDF signé altéré après signature (1 octet modifié dans `/Type /Page`)** : `intact=False`, **`valid=True`**, `bottom_line=False` → **CONSTAT DE SÉCURITÉ CRITIQUE**.
  3. **PDF signé valide + aucune racine de confiance (CA non approuvée)** : `intact=True`, `trusted=False`, `bottom_line=False` → **PASS**.

### Recommandation technique normative pour `TS-023`
- **`pyHanko 0.38.2` est compatible Python 3.14 + `cryptography 51.0.1`** et techniquement viable pour le scellement et la vérification PAdES côté serveur (remplacement futur des vérificateurs injectés dans `trust/verification_report.py`).
- **Piège critique à verrouiller impérativement dans tout adaptateur `pyHanko`** : `status.valid` seul ne garantit **pas** l'intégrité des octets du PDF (`valid=True` même avec `intact=False`). L'adaptateur TitanSign devra exiger simultanément :
  - `status.intact is True` (intégrité des octets signés),
  - `status.valid is True` (validité cryptographique CMS),
  - `status.trusted is True` (chaîne de certificats ancrée sur les racines autorisées, jamais de racine auto-signée en production),
  - `status.bottom_line is True` (verdict global),
  - et distinguer explicitement `Check.UNAVAILABLE` / `Check.NOT_CHECKED` (révocation OCSP/CRL ou horodatage TSA indisponible) de `Check.PASS`.
- **Dépendances CI / `pyproject.toml` (hors allowlist `titansign-backend`)** :
  - Pour éliminer les 2 tests `pypdf` ignorés dans `TitanSign focused validation` (`test_titansign_operational_issuance.py:668`), le propriétaire du périmètre dépendances/CI peut ajouter `"pypdf>=6.0,<7"` dans `pyproject.toml` (`[project.optional-dependencies].dev`) sur `integration/titansign-core`.
  - L'ajout de `pyhanko` dans `pyproject.toml` devra faire l'objet d'un lot dédié de dépendances après arbitrage certificats/PKI/TSA.

---

## 2. Qualification de restauration isolée PostgreSQL 17 (TS-029)

- **Protocole exécuté** : deux instances PostgreSQL `17.10-bookworm` éphémères isolées (`ts_src` → `pg_dump --schema=ts_ergon --no-owner` → copie vers `ts_dst` vierge → `psql -v ON_ERROR_STOP=1 -f`), avec contrôle d'empreinte SHA-256 du dump (`7bc9650071edfd1e0b1629ba4e8c5901c0fe16c77349a7ce7496132b061462e4`) et vérification des lignes et références KMS (`restored_rows=2`, `restored_keys=ergon-kek-v1,ergon-kek-v1`).
- **Résultat** : **TESTÉ RÉELLEMENT** sur environnement isolé (zéro contact avec une base ERP/production).
- **Restant avant clôture G7** : exécution du runbook complet sur un jeu DB + stockage objet privé chiffré + vérification `verify_recovery_manifest` avec RPO/RTO approuvés par le responsable exploitation.

---

## 3. Inventaire des décisions métier, juridiques et exploitation restant à obtenir

| Domaine | Décision attendue | Propriétaire | Impact |
|---|---|---|---|
| **Matériel & licences Wacom** (`TS-002`, `TS-013`, `TS-014`, `TS-015`) | Modèle physique STU exact, pilotes/firmware, SKU commercial, contrat de licence SDK et droit de redistribution | Propriétaire / Client | Maintient `TS-013/014/015` matériels & commerciaux **OFF** jusqu'à qualification physique |
| **Documents opérationnels** (`TS-020`) | Validation métier de la matrice rôles/zones pour bons de sortie internes, commandes fournisseurs et règlement intérieur (laissé désactivé) | Propriétaire métier | Bloque l'activation de ces gabarits secondaires |
| **Coordination ERP-SYNC** (`TS-017/018/019/020`) | Montage de l'adaptateur `apply_erp_projection` côté ERP-SYNC et recette conjointe Codex/Gemini | Orchestrateur + Codex | Maintient les projections opérationnelles en état `UNPROJECTED` côté TitanSign |
| **Dépendances & CI** (`TS-019/020`, `TS-023`, `TS-014`) | Ajout de `pypdf>=6.0,<7` dans `pyproject.toml` (`integration/titansign-core`), décision d'intégration `pyhanko`, et job CI dédié pour `packages/titansign_bridge/tests/` | Mainteneur CI / Dépendances | Rend exécutables en CI les 2 tests `pypdf` et les 87 tests Wacom Bridge |
| **Juridique & conformité** (`TS-003`, `TS-022`, `TS-024`) | Cadre CMIL, consentement, durée de rétention, sous-traitance DocuSign/signotec et politique e-mail distant | Juriste / Propriétaire | Maintient fournisseurs externes et SMTP live **OFF** |
| **PKI / KMS / Exploitation** (`TS-008`, `TS-023`, `TS-029`) | Certificat entreprise, TSA/OCSP, KMS/HSM réel, stockage privé immuable, RPO/RTO et audit indépendant | Exploitation / Propriétaire | Requis avant toute mise en production et clôture G5/G7 |
| **Biométrie & SaaS** (`TS-026/027/028/030/031`) | Confirmés **DIFFÉRÉS / DÉSACTIVÉS POUR ERGON** | Propriétaire | Hors chemin critique Ergon |
