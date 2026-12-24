# Facturation et paiements

Source prioritaire : `docs/references/source/Document_A_CDC_Technique_Evenementiel_v3.4.pdf`
et `docs/references/source/Document_B_Presentation_Metier_Evenementiel_v3.4.pdf`.
Voir aussi `docs/audits/F92_HAHITANTSOA_LIFECYCLE_SOURCE_TRACE.md`.

- INV-007 : moyens de paiement acceptes : Cash, MVola, Cheque et Virement.
- INV-008 : chaque paiement valide genere un recu.
- INV-009 : echeances conformes aux contrats officiels (Article 5) :
  - **Hahitantsoa** : versement contractuel forfaitaire a la signature, puis solde en deux tranches de 50 % — premiere tranche **1 mois avant l'evenement au plus tard (`M-1` calendaire)**, deuxieme tranche **10 jours avant l'evenement au plus tard (`J-10`)** avec la caution (Article 7).
  - **Titan** : acompte de 25 % a la signature, puis solde et depot de garantie **5 jours avant l'enlevement au plus tard (`J-5`)**.
- INV-012 : les statuts MVola/paiement `PENDING`, `CONFIRMED`, `FAILED`, `CANCELLED` et
  `RECONCILED` sont des statuts de paiement et ne doivent pas etre reutilises comme statuts de
  cycle de vie de reservation Hahitantsoa.
- INV-016 : les factures portent le suffixe `-FA` (ex. `T-003/2026-FA`, `H-001/2026-FA`) et les reçus portent la séquence `-REC-{seq:02d}` rattachée au dossier canonique. Voir [`DEC-008`](../decisions/DEC-008-dossier-and-document-numbering-standards.md).
- INV-018 : dans le domaine Hahitantsoa, aucun paiement ou versement contractuel de reservation (`deposit`, `date_reservation`) ne peut etre cree ou confirme tant que le contrat officiel n'a pas ete signe par le client et que son delai de validite n'est pas expire (`contract_valid_until >= now()`). Le terme « acompte » est proscrit des procedures Hahitantsoa au profit de « versement contractuel ». Voir [`DEC-009`](../decisions/DEC-009-reservation-contract-sequencing-and-access-rules.md).

Un proforma reste une estimation. Un contrat signe est immuable ; toute modification passe par proforma de modification puis avenant.

Pour les montants officiels, cautions, versements contractuels, TVA, pénalités et références administratives, voir [`official-amounts.md`](official-amounts.md).

