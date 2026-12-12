# TS-019/020 — Operational-document issuance candidate

Status: isolated development candidate, not enabled, not merged, no release gate passed.
Scope: TitanSign issuance only. No SYNC, stock, billing, document generation or
logistics status writer is changed. Do not expose this service directly via HTTP.

## Verified source anchors

- SYNC #983 at `2bd40c284b89e2bab7a90574c52b5de158bd13ea`:
  `documents/registry.py` blob `366b7cc054667a22544fc98ce7370e07945955da`,
  `documents/models.py` blob `2c1f25fb6a346246217aedb10a9d2432619b2f94`,
  `documents/authorization.py` blob `95d5cba2b69f2c85d0f5c3e717896f56bde2dd2f`,
  `logistics/models.py` blob `84bab7ed8689a507348acbf806e9dfc957c68743`,
  `logistics/services.py` blob `6b84d4ed6c15eea2cb1d9de8473664e07797201d`.
- TitanSign #990 at `8535df551492c0934f7d483892e3c59c7ad28dfd`:
  `erp_issuance.py` blob `846ea92248a1699e17fe88ae8d9b2b25f0b3452b`,
  `fields.py` blob `a98c294582b59505864ec22e4b85329db73ef9d5`,
  `policies.py` blob `0574bd400b8acc265ba5775e1c2cbb365ec3fe80`.
- TS-023 PDF budget candidate: `pdf_limits.py` from the approved configurable
  limit patch, default 100 MiB; no new fixed PDF limit.

## Contract and boundaries

`operational_issuance.issue_operational_request` composes the existing issuer
and immutable policy writer. Only an authorized, persisted employee within the
configured Ergon tenant can call it. The server supplies explicit approved
policies per exact template; no signatory or signature rectangle is invented.
The conservative initial access rule is `canSensitiveWrite`, plus
`canOperateLogistics` for logistics. Confirm the role matrix before enabling.
The approval map has no built-in defaults. The resolver must verify a durable
immutable revision association, private PDF bytes, exact activity, dossier,
document, event, application provenance, participant identities and policy.
The callback and page-count parser are server-only dependencies, not HTTP inputs.
The caller must bound storage reads before allocating bytes; the adapter verifies
the agreed PDF budget on the returned bytes and does not itself stream storage.

The adapter locks dossier, event if applicable, then document; it delegates
request/participants/policy writes to the existing Core in the same default
PostgreSQL transaction. This order is a candidate, not a global concurrency
proof. Revalidate authorization and expiry before returning. A handover must
already have its exact generated/issued document attached via
`LogisticsEvent.document_instance`, be completed, require signature, and remain
pending without any legacy signed markers. A receipt of application must be
current for BL, BR, preparation and final invoice. Receipts for historical
payments retain their own provenance; the adapter does not revise those bytes.

15 exact registered template keys are covered (5 logistics keys, 10 other
keys). No contract/amendment bypass, catalogue-only house rules, internal stock
release or supplier purchase order. The latter two need separate ownership and
policy work. Existing BL/invoice authorization is called unchanged.

## Integration blockers and acceptance checklist

1. **Freeze service:** supply the actual persisted non-contract revision
   resolver. Do not use document IDs as arbitrary revision IDs or freeze from
   caller-provided metadata. Verify stored object bytes and immutable keys.
2. **Handover:** the old `complete_handover_passation` sets a signature marker
   before generating its delivery PDF and issuing stock; it is not a TitanSign
   proof and cannot be called from the issuance adapter. Provide an authorized
   pre-signature document link and preserve exceptions separately. The return
   document also needs a verified effective-application link. Do not silently
   populate missing provenance or backfill a legacy marker as proof.
3. **Policies:** confirm signatories, allowed methods and page rectangles for
   each actual template and operation. No automatic default/fallback.
4. **Core:** activate only after the approved migrations, role permissions,
   private storage and verifier have been qualified. Review all other lock
   orders and real ORM transaction rollback under PostgreSQL.
5. **Finalization:** independently verify the completed request and final PDF,
   and revalidate the exact current revision and event under locks. Apply only
   through the responsible business service in an authorized transaction;
   never mark a signature received on issuance or capture alone. Existing
   exceptions are not electronic signatures. Do not issue stock or change a
   payment from this adapter.
6. **Recipe:** exercise Titan/Hahitantsoa outbound and return, V1/V2 provenance,
   wrong owner, stale document, invalid PDF, policy field beyond page count,
   permission revoked during issue, full-payment guard, pending versus exception,
   duplicate request, rollback after policy writer failure, real API/E2E.
7. **Qualification:** local pure and composition tests simulate ORM and writers;
   actual page parsing is optional in tests using pypdf. Django, PostgreSQL,
   real provider evidence, RLS/role configuration, and integration CI remain
   necessary. Keep feature disabled until gates and human decision.

This patch is additive. Apply after Core #990 and the TS-023 PDF limit module.
No dependency on the SYNC writer patches is introduced. The current SYNC source
models are read-only dependencies, and are not modified here.
