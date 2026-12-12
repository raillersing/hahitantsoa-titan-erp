# TS-014 — Isolated local pairing candidate

Status: **synthetic implementation, NOT an installed bridge, not a protocol
approved for production**. No SDK, network listener, device I/O, real data,
license, private key or ERP state mutation. The path is a proposed separate
package; confirm the delivery reservation before importing it into the ERP.

## Scope and baseline

- TS-014 requirements: `docs/audits/titansign/02_TECHNICAL_SPEC.md` and
  `03_BACKLOG.md` at `40979f5f89629c921742389bf220393c5dd0fda0`.
- Session scope: `backend/apps/signatures/challenge.py` at #982
  `fcc92d58f27b501849e30fdb0d0f6c04666fe3f2`.
- Native STU provider identifier: `backend/apps/signatures/provider_registry.py`
  at #981 `2b3a43edb9a28e487d9ab3d39d88a3e886e49ed8`.
- The #979 synthetic device protocol remains in-process only and is **not**
  promoted into a network protocol by this candidate.

## Trust boundaries and proposed contract

1. Native local code creates one `PairingGate` after local device selection,
   using a trusted public key, exact HTTPS ERP origin, numeric loopback endpoint
   (IPv4 or IPv6), and a local device reference. The key and configuration must
   never be selected by the browser. No actual key provisioning is implemented.
2. A future authenticated ERP service must authorize the actor, participant,
   policy, exact document and revision, STU entitlement/capabilities, device,
   and live session. It may sign the ticket only after checking those bindings
   and must constrain ticket expiry to the session expiry. The issuer is NOT
   implemented here. The current #982 session issuer is native_web only.
3. The signed message is `SIGNING_PREFIX || canonical_ticket(payload)`, Ed25519,
   with a versioned domain separator and strict canonical JSON (ASCII, sorted
   keys, no extra whitespace). All fields are strings except integer Unix
   seconds `issued_at` and `expires_at`. See `_FIELDS` for the exact allowlist.
   The full server session scope is retained; `bridge_id`, `origin`, `host`,
   `device_ref` and time bounds are additionally bound. The proposed maximum
   lifetime is 120 s; product acceptance and issuer enforcement remain open.
4. An eventual HTTP adapter must supply raw header occurrences and real socket
   addresses, never JSON fields or forwarded values for that information. Both
   socket addresses must match the configured loopback address. The gate rejects
   mismatching/duplicate Host/Origin, forwarding headers, unsafe methods and
   malformed/oversized inputs. This is input validation, not a socket bind or
   browser CORS/TLS/Private Network Access implementation. The adapter must
   bound parsing and body size before allocation and handle browser preflight.
5. `stage` verifies the server signature and exact pairing scope, then changes
   `new -> pending` atomically. `approve` is native-only, after explicit local
   review of that exact ticket digest, never an HTTP/browser action. The trusted
   local UI must show the reviewed scope and document identity. `active_scope`
   returns immutable metadata, not an authorization to reuse or submit a proof.
6. One gate accepts one ticket. Concurrent staging has at most one winner.
   A fresh gate has a fresh random bridge ID; old tickets cannot be reused.
   Cancel, disconnect and revocation must call `close`. Pending/paired state
   expires against both wall and monotonic clocks and cannot reopen after close.
   The OS wall clock is a trusted input at stage; this is not a trusted timestamp
   service. Expiration is evaluated on access; a future transport must implement
   timer-driven cleanup and atomically stop in-flight device operations. Do not
   cache returned scope as a capability. Server-side revocation and challenge
   consumption still need the existing transactional ERP services.

## Deliberate exclusions / remaining acceptance

- No listening socket, TLS, CORS, browser access, authenticated subsequent
  commands, installer, binary signature, secure updates, native UI or device
  authorization. No claim of protection against a hostile local OS/process.
- No server issuer, signing key lifecycle, key pinning deployment or session
  mount. No production endpoint or permission configuration.
- No Wacom SKU compatibility, commercial SDK or legal/license validation.
- No biometrics, handwriting data, PDF bytes, evidence or logging of tickets.
- TS-013 physical proof and license, TS-014 transport and OS tests, TS-015 SDK
  rights and TS-016 physical acceptance remain mandatory. The test signer is
  ephemeral and synthetic, not a production issuer.

## Isolated tests (reproducible declared environment)

Declared test environment matching the ERP toolchain:
- Python `3.14` (`python:3.14-slim` / `hahitantsoa_titan_erp_agent_ci_backend:local`)
- `cryptography>=51.0.1,<52`
- `pytest>=9.0`

From the repository root:

```sh
PYTHONPATH=packages/titansign_bridge python -m pytest -v packages/titansign_bridge/tests/
```

This runs both `test_bridge_pairing.py` (83 pairing/anti-replay/loopback tests)
and `test_synthetic_transport.py` (synthetic loopback transport, disconnect,
permission refusal, and `DisabledPhysicalWacomAdapter` fail-closed guard).
Physical Wacom STU hardware, OS drivers, firmware, and commercial SDK licenses
remain explicitly **OFF / unqualified**. No new third-party dependency is
proposed beyond `cryptography` already specified by the ERP.
