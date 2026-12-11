# TS-024 — Remote invitations (qualification candidate)

- Additive candidate, no runtime route, notification, migrations or ERP/SYNC change.
- The 256-bit token is returned only at issuance; storage retains a scope-bound
  digest. Use a private authenticated POST exchange. A GET, mail scanner or link
  preview must not consume a token. Never log the token, recipient reference,
  consent content or URL carrying credentials; no third-party scripts/referrers.
- A link is not identity proof. Independently authenticate the intended signer
  and bind the result and explicit consent to the exact current frozen request,
  participant, document, policy and consent. CurrentAccess is a server-only
  dependency contract, not an HTTP serializer. No client-supplied booleans.
- Invitation lifetime is provisionally capped at 24h and at request expiration.
  All comparisons are UTC, with exclusive expiry. A reissue requires explicit
  authorized closure of the previous issued row, including expired rows.
- `exchange_invitation` requires an outer PostgreSQL transaction. The trusted
  resolver locks revision (when applicable), request and participant before
  invitation lock, and rechecks authorization. It must not do network I/O.
  The session factory must create the exact Core session on the same connection,
  bind it to the participant and frozen capabilities, and recheck permissions,
  consent and expiry. No production remote session factory is implemented here.
  Return a session UUID only; never treat redemption as a completed signature.
  A rollback of the outer transaction rolls back both session and redemption.
- DDL is a candidate, not a migration: runtime grants, FK/association checks to
  actual Core tables, audit integration, guards attestation, deployment review,
  retention and controlled purge are still needed. Terminal history is preserved.
- Ingress rate limiting, request/participant locking
  with actual Core, revocation of already-created sessions through Core,
  identity verification, secure mail delivery and user-facing screens are
  separate required work. The 24h cap is provisional, not a legal conclusion.

The dedicated PostgreSQL test uses only an isolated generated schema, synthetic
identity and a fixture session table. It tests concurrency and transaction
rollback, not actual remote Core sessions or production authorization.

## Access gate (increment)

`throttled_exchange` is the candidate remote POST service boundary. The counter
transaction commits independently before lookup and before Core locks. Do not
wrap the endpoint in ATOMIC_REQUESTS. All routed attempts count, including
incorrect tokens, unknown well-formed IDs and failed session creation. Invalid
routes/IDs, distributed abuse and overall request volume must also be limited
by trusted ingress. The ingress must strip untrusted forwarded headers and
resolve the peer address from the deployment's trusted proxy chain. No per-target
global lockout: a separate source does not consume another source's target quota.
Fixed windows allow bursts at window boundaries; NAT and IPv6 /64 sharing can
cause legitimate users to share a budget. Initial limits are 30/source/minute
and 5/source+tenant+invitation/minute, not measured production capacity.

Store only keyed HMAC pseudonyms and counts; pseudonyms are not anonymous data.
Use a dedicated stable secret from server secret management. Rotation resets
limits. Restrict INSERT/UPDATE/SELECT grants to the service and DELETE to
maintenance, no DDL privileges. Run bounded `purge_old_attempts` periodically;
it retains current and two preceding windows (older rows remain until purged).
Migration, privileges, ingress, HTTP response normalization, rate limiting of
identity/OTP and invitation issuance, and a maintenance scheduler remain open.
Never expose the unthrottled exchange directly as a public endpoint.

## Notification composition (increment)

`prepare_invitation_message` builds a transient plain-text email from a freshly
resolved recipient and current invitation. The caller must authorize the
recipient/mailbox against persisted Core state, validate the exact public origin
against deployment configuration, and invoke it while the original issued token
is still available. It must not persist or log the message body. This module
neither sends nor queues email; the transport and retry/reissue policy are open.
The proposed `/sign/remote/{tenant}/{invitation}#token=...` route requires a
first-party FE implementation that clears the fragment, does not load tracking
scripts or use link rewriting, and exchanges the token privately with POST after
identity and consent checks. The fragment avoids sending the token in ordinary
HTTP GET, but email providers, browsers and their extensions can still see it.
GET must not redeem an invitation. Only canonical HTTPS DNS origins without a
port/path and a conservative ASCII mailbox subset are accepted by this candidate.
No SMTP, notification transport, actual identity or FE validation was performed.
