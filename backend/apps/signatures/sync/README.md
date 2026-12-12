# TS-025 — Offline capture candidate (TitanSign only)

Scope: signature capture in temporary absence of a network connection. This is
not ERP documentary SYNC. The additive modules do not expose an endpoint,
operate hardware, register tickets, store files, or complete a signature.

- A trusted issuer must lock the current request, participant and enrolled device,
  check policy, consent, provider eligibility and identity, then durably register
  a fresh nonzero ticket UUID before issuing a signed canonical claim. The
  Ed25519 signing key remains server-side. The verifier uses a pinned key and
  expected key ID, never a public key supplied by the ticket. No fallback.
- Scope includes tenant, request, revision, participant, device, provider,
  document, policy, consent and capabilities. The provisional maximum TTL is
  3600 seconds, clipped to request expiry. Only native_web/native_wacom_stu are
  candidate provider identifiers, not proof of their offline readiness.
- AES-256-GCM uses a random 96-bit nonce and a dedicated per-ticket key supplied
  by a future secure provisioning service. AAD includes the fingerprint of the
  exact signed ticket. The 16 MiB bound covers capture payloads, not PDFs. Do not
  derive keys from a link or password, reuse a key across tickets, or persist raw
  keys in browser storage. Limit encryptions per ticket; qualify OS-backed
  key storage, atomic durable writes, retention/purge and reboot recovery.
- On upload, the server uses its own clock and re-resolves all current rights,
  device enrollment, consent, policy and request state under Core locks. It must
  verify the signed ticket against the stored issuance, check revocation, then
  atomically consume the ticket once and stage verified evidence. The verifier
  and decryptor are pure and are not replay protection. A signed ticket or
  successfully decrypted capture never implies an authenticated signer or a
  trusted capture time. Use an explicit pending local state until reconciliation.
- Expired tickets are rejected at upload, even if the device claims the capture
  took place earlier. This conservative rule needs product review and a recovery
  path without silently extending expired authorization.
- Remaining: migrations, issue/revoke/consume store, device authentication and
  key provisioning, idempotent reconciliation, secure local storage, clock
  rollback/reboot tests, browser/bridge capture and real PostgreSQL concurrency.
  No integration with SYNC, production, notifications, or Wacom SDK.

Tests use cryptography's real Ed25519 and AES-GCM implementations, with synthetic
keys and captures. No external devices or vendor endpoints are used.
