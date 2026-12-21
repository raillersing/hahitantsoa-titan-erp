# STOCK-SYNC — availability by quantity (candidate)

The legacy model reserved an entire inventory reference on any overlap. This
candidate shares a single capacity calculation for material/article across Titan
and Hahitantsoa. Existing active reservation blocks are retained; no migration
or historical rewrite is needed. A block tied to a confirmed dossier takes its
quantity from the effective non-deleted dossier line. Manual, orphaned and
inconsistent blocks remain exclusive. Legacy material_pack references remain
exclusive; package compositions that expand into item lines consume each
component's quantity.

Capacity uses current healthy physical stock (existing ledger), less peak
simultaneous undelivered commitments on the half-open interval. Already-out
units tied to the same allocation are not subtracted twice. Replacing an
existing dossier excludes only that dossier's quantitative commitment and
credits its already-out units; the public catalogue never receives this credit.
No future return is assumed before it is validated. This is intentionally
conservative if an unrelated delivery is still outstanding. No stock changes
occur when reading availability.

## Qualification and activation

The feature is OFF by default. Enable only in the isolated candidate environment
with INVENTORY_QUANTITATIVE_AVAILABILITY_ENABLED=true, consistently for all
backend workers, then qualify real PostgreSQL 17/18 and Chromium for both
activities. The collective compose file passes the variable through. Do not
enable in production from this draft.

Required before production activation:
- Reproduce client 500 / 200 / 300 through the real wizard, both directions.
- Confirm concurrent dossiers totaling 500, refuse 501 under the shared item lock.
- Test simultaneous non-overlapping, partially overlapping, adjacent periods.
- Test amendments V1/V2/V3, same-dossier exclusion and corrective returns.
- Test dispatch, return, damage, loss, cancelled and deleted records, packs,
  manual blocks, missing lines, zero and legacy untracked stock.
- Inventory legacy imports and zero quantities on a restored snapshot. Do not
  infer stock from a missing record or use unbounded capacity. Resolve anomalies.
- Run existing full backend/frontend CI, real-browser tests and independent
  review. Confirm no regression in payments, signatures or venue locking.

Do not change the status of historical dossiers. Turning the flag OFF restores
whole-reference discovery/validation but cannot undo newly confirmed shared
reservations. Never cancel commitments automatically when rolling back.

## Audit of an authorized local restoration

Run `manage.py audit_stock_sync --days 90` with the database connection bound
to the authorized isolated restoration. The command reports aggregate JSON on
stdout. It reads a PostgreSQL repeatable-read snapshot in a read-only
transaction. The chosen horizon starts at the time of the audit. The
denominator covers non-deleted article and material references. The report
counts unowned manual blocked rows separately from orphan reserved rows.

Review separately the references at zero with ledger or positive initial
evidence and those at zero without evidence. The legacy numeric field defaults
to zero and cannot recover whether a zero without history was entered or left
unspecified. Compare movement anomalies, over-commitment, reserved blocks
without a live dossier or matching line, and OFF/ON quantity or blocking
differences. Preserve the aggregate locally and resolve anomalies through the
approved business process.

## Browser and database evidence

Use the compiled frontend for runtime acceptance and record startup,
navigation, workflow transitions and response timing independently. The manual
CI job has isolated OFF/ON legs. The ON catalogue smoke test checks both
assistants before confirmation. Qualification still requires the 500/200/300
complete UI journeys in both directions, the 301 refusal, stale-session
revalidation, reload and the cancellation release. An API scenario and a
skipped manual job leave these requirements pending.

Re-run the two real confirmation services on PostgreSQL 17 and 18. The
concurrency test must observe the second backend PID waiting on the first
transaction before release, then verify both outcomes, audit and residual
stock. Record the exact commit or patch fingerprint for each result.
