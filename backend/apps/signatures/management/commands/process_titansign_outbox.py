"""Durable TitanSign outbox consumer & projection recovery command (LOT C4).

Replays durable `UNPROJECTED` operational receipts and explicitly named
`quarantined` outbox candidates against real ERP-SYNC services inside
PostgreSQL transactions, re-verifying the full `OperationalRevision`,
`FinalizationBinding`, canonical manifest, and signed PDF bytes before mutating
ERP state. Survives process restarts without relying on in-memory callbacks.
"""

from __future__ import annotations

import json
from functools import partial
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction

from apps.signatures.erp_runtime_gateway import (
    DjangoDefaultStoragePDFStore,
    _resolve_erp_pdf_storage_paths,
    _runtime_schema,
    _runtime_tenant_id,
    _titansign_search_path,
)
from apps.signatures.erp_sync_adapter import (
    _load_operational_revision_with_bytes,
    _lock_document_orm,
    _lock_dossier_orm,
    _mark_outbox_delivered_in_tx,
    project_erp_signed_document_atomic,
    verify_signed_pdf_strict_bytes,
)
from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.lifecycle import SessionState, SignatureLifecycleError
from apps.signatures.models import (
    SignatureEvidenceEnvelope,
    SignatureParticipant,
    SignatureRequest,
)
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
    list_unprojected_receipts_pg,
    replay_quarantined_candidate_pg,
    replay_unprojected_receipt_pg,
)
from apps.signatures.outbox_store import OutboxCandidate, list_quarantined_candidates
from apps.signatures.paper_finalization_binding import build_paper_finalization_binding
from apps.signatures.paper_sealed_artifact import PAPER_SEALED_PROVIDER
from apps.signatures.paper_sealed_runtime import read_verified_paper_pair
from apps.signatures.policy_repository import load_request_policy
from apps.signatures.trust.pyhanko_verifier import (
    inspect_pdf_pades_detailed,
    make_strict_pyhanko_callback,
)
from apps.signatures.trust.signer_provider import load_runtime_trust_roots_pem


def _reconstruct_verified_binding(
    *,
    schema: str,
    tenant_id: UUID,
    request_id: UUID,
    signed_sha: str,
    using: str,
) -> tuple[FinalizationBinding, str, str]:
    """Rebuild canonical `FinalizationBinding`, provider, and private PDF storage path."""
    req = SignatureRequest.objects.using(using).filter(pk=request_id, tenant_id=tenant_id).first()
    if req is None:
        raise SignatureLifecycleError("signature_operational_target_invalid")
    participants = tuple(
        SignatureParticipant.objects.using(using).filter(request=req).order_by("position")
    )
    if not participants:
        raise SignatureLifecycleError("signature_operational_finalization_invalid")

    # Check approved paper scan submission first
    scan_table = f'"{schema}"."titansign_paper_scan_submission"'
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"""
            SELECT review_id, storage_path, scan_sha256, scan_size_bytes
            FROM {scan_table}
            WHERE tenant_id = %s AND request_id = %s AND revision_id = %s
              AND review_status = 'approved'
            ORDER BY created_at DESC
            LIMIT 2
            """,
            [tenant_id, request_id, req.revision_id],
        )
        scan_rows = cursor.fetchall()

    if scan_rows:
        if len(scan_rows) != 1:
            raise SignatureLifecycleError("signature_operational_finalization_conflict")
        review_id, scan_storage_path, scan_sha, scan_size = scan_rows[0]
        _, _, final_path = read_verified_paper_pair(
            tenant_id=tenant_id,
            request_id=req.pk,
            revision_id=req.revision_id,
            scan_path=scan_storage_path,
            scan_sha=scan_sha,
            scan_size=scan_size,
            final_sha=signed_sha,
            store=DjangoDefaultStoragePDFStore(),
            using=using,
        )
        binding = build_paper_finalization_binding(
            tenant_id=tenant_id,
            request_id=req.pk,
            revision_id=req.revision_id,
            original_sha256=req.document_sha256,
            policy_sha256=req.policy_sha256,
            review_id=review_id,
            scan_sha256=scan_sha,
            final_sha256=signed_sha,
            participants=tuple((p.pk, p.role) for p in participants),
        )
        provider = (
            PAPER_SEALED_PROVIDER if scan_sha != signed_sha else "titansign_paper_scan_review"
        )
        return binding, provider, final_path
    else:
        items: list[ExpectedRoleEvidence] = []
        for p in participants:
            env = (
                SignatureEvidenceEnvelope.objects.using(using)
                .select_related("record__receipt__session")
                .filter(
                    record__receipt__session__participant=p,
                    record__receipt__session__state=SessionState.CONSUMED.value,
                    record__receipt__session__consumed_at__isnull=False,
                )
                .order_by("-created_at")
                .first()
            )
            if env is None:
                raise SignatureLifecycleError("signature_finalization_incomplete")
            items.append(
                ExpectedRoleEvidence(
                    participant_id=p.pk,
                    role=p.role,
                    evidence_id=env.record.evidence_id,
                    manifest_sha256=env.record.manifest_sha256,
                    key_ref=env.key_ref,
                )
            )
        role_evidence = tuple(items)
        provider = "titansign_native_visual"
        storage_path = f"titansign/{tenant_id}/{req.revision_id}/{req.pk}/final/{signed_sha}.pdf"

    binding = FinalizationBinding(
        tenant_id=tenant_id,
        request_id=req.pk,
        revision_id=req.revision_id,
        original_sha256=req.document_sha256,
        policy_sha256=req.policy_sha256,
        final_sha256=signed_sha,
        roles=role_evidence,
    )
    return binding, provider, storage_path


def _verify_replay_pdf_bytes(
    orig_bytes: bytes,
    signed_bytes: bytes,
    rev_obj: object,
    bind_obj: FinalizationBinding,
    *,
    using: str = "default",
) -> None:
    """Verify structural integrity AND PAdES cryptographic validity when present or required."""
    verify_signed_pdf_strict_bytes(orig_bytes, signed_bytes, rev_obj, bind_obj)
    detail = inspect_pdf_pades_detailed(signed_bytes, expected_min_signatures=1)
    policy, _ = load_request_policy(
        tenant_id=bind_obj.tenant_id, request_id=bind_obj.request_id, using=using
    )
    if detail.signature_count == 0 and detail.reason != "no_embedded_signature":
        raise SignatureLifecycleError(f"signature_pades_failed:{detail.reason}")
    if detail.signature_count > 0 or policy.pades_seal_required:
        pades_cb = make_strict_pyhanko_callback(trust_roots_pem=load_runtime_trust_roots_pem())
        pades_cb(orig_bytes, signed_bytes, rev_obj, bind_obj)


def process_unprojected_titansign_receipts(
    *,
    actor: object,
    schema: str | None = None,
    tenant_id: UUID | None = None,
    limit: int = 25,
    event_id: UUID | None = None,
    replay_quarantined: bool = False,
    using: str = "default",
) -> dict[str, object]:
    """Durably replay unprojected receipts (or an explicit quarantined outbox candidate)."""
    resolved_schema = schema or _runtime_schema()
    resolved_tenant = tenant_id or _runtime_tenant_id()
    pdf_store = DjangoDefaultStoragePDFStore()
    replayed_quarantined = 0
    projected = 0
    failed = 0
    error_codes: dict[str, int] = {}

    def _record_error(exc: Exception) -> None:
        code = (
            exc.code
            if isinstance(exc, SignatureLifecycleError)
            else f"unexpected_{type(exc).__name__}"
        )
        error_codes[code] = error_codes.get(code, 0) + 1

    if replay_quarantined and event_id is not None:
        quarantined_items = list_quarantined_candidates(
            schema=resolved_schema, tenant_id=resolved_tenant, limit=1000, using=using
        )
        matched = [c for c in quarantined_items if c.event_id == event_id]
        for cand in matched:
            try:
                with transaction.atomic(using=using):
                    with _titansign_search_path(schema=resolved_schema, using=using):
                        op_rev = _load_operational_revision_with_bytes(
                            schema=resolved_schema,
                            tenant_id=resolved_tenant,
                            revision_id=cand.revision_id,
                            using=using,
                        )
                        # F03 canonical lock order: Draft -> Document before outbox/receipt locks
                        _lock_dossier_orm(
                            activity=op_rev.target.activity,
                            dossier_id=op_rev.target.dossier_id,
                            using=using,
                        )
                        _lock_document_orm(
                            activity=op_rev.target.activity,
                            dossier_id=op_rev.target.dossier_id,
                            document_id=op_rev.target.document_id,
                            using=using,
                        )
                        binding, provider, signed_path = _reconstruct_verified_binding(
                            schema=resolved_schema,
                            tenant_id=resolved_tenant,
                            request_id=cand.request_id,
                            signed_sha=cand.final_sha256,
                            using=using,
                        )
                        signed_bytes = pdf_store.read_bytes(signed_path)

                        def _apply_q(
                            proj_receipt: OperationalFinalizationReceipt,
                            alias: str,
                            *,
                            _sp: str = signed_path,
                            _sb: bytes = signed_bytes,
                            _prov: str = provider,
                        ) -> None:
                            project_erp_signed_document_atomic(
                                schema=resolved_schema,
                                receipt=proj_receipt,
                                actor=actor,
                                signed_document_storage_path=_sp,
                                signed_pdf_bytes=_sb,
                                signature_provider=_prov,
                                using=alias,
                            )

                        res = replay_quarantined_candidate_pg(
                            schema=resolved_schema,
                            revision=op_rev,
                            binding=binding,
                            candidate=cand,
                            signed_pdf_bytes=signed_bytes,
                            verify_signed_pdf=partial(_verify_replay_pdf_bytes, using=using),
                            apply_erp_projection=_apply_q,
                            using=using,
                        )
                        if res.projection_status is ProjectionStatus.PROJECTED:
                            replayed_quarantined += 1
                            projected += 1
            except Exception as exc:
                failed += 1
                _record_error(exc)
        return {
            "replayed_quarantined": replayed_quarantined,
            "projected": projected,
            "failed": failed,
            "scanned": len(matched),
            "error_codes": error_codes,
        }

    unprojected = list_unprojected_receipts_pg(
        schema=resolved_schema,
        tenant_id=resolved_tenant,
        limit=limit,
        using=using,
    )
    if event_id is not None:
        unprojected = tuple(item for item in unprojected if item.outbox_event_id == event_id)

    for item in unprojected:
        try:
            with transaction.atomic(using=using):
                with _titansign_search_path(schema=resolved_schema, using=using):
                    _, signed_path = _resolve_erp_pdf_storage_paths(
                        schema=resolved_schema,
                        tenant_id=resolved_tenant,
                        request_id=item.request_id,
                        using=using,
                    )
                    signed_bytes = pdf_store.read_bytes(signed_path)
                    # Read exact signed_pdf_sha256 from receipt table
                    rec_table = f'"{resolved_schema}"."titansign_operational_projection_receipt"'
                    with connections[using].cursor() as cursor:
                        cursor.execute(
                            f"""
                            SELECT original_pdf_sha256, signed_pdf_sha256
                            FROM {rec_table}
                            WHERE tenant_id = %s AND outbox_event_id = %s
                            """,
                            [resolved_tenant, item.outbox_event_id],
                        )
                        digests_row = cursor.fetchone()
                    if digests_row is None:
                        raise SignatureLifecycleError("signature_operational_finalization_conflict")
                    orig_sha, signed_sha = digests_row

                    op_rev = _load_operational_revision_with_bytes(
                        schema=resolved_schema,
                        tenant_id=resolved_tenant,
                        revision_id=item.revision_id,
                        using=using,
                    )
                    # F03 canonical lock order: Draft -> Document before outbox/receipt locks
                    _lock_dossier_orm(
                        activity=op_rev.target.activity,
                        dossier_id=op_rev.target.dossier_id,
                        using=using,
                    )
                    _lock_document_orm(
                        activity=op_rev.target.activity,
                        dossier_id=op_rev.target.dossier_id,
                        document_id=op_rev.target.document_id,
                        using=using,
                    )
                    binding, provider, _ = _reconstruct_verified_binding(
                        schema=resolved_schema,
                        tenant_id=resolved_tenant,
                        request_id=item.request_id,
                        signed_sha=signed_sha,
                        using=using,
                    )
                    manifest_sha = finalization_manifest(binding)
                    candidate = OutboxCandidate(
                        event_id=item.outbox_event_id,
                        tenant_id=resolved_tenant,
                        request_id=item.request_id,
                        revision_id=item.revision_id,
                        original_sha256=orig_sha,
                        final_sha256=signed_sha,
                        manifest_sha256=manifest_sha,
                    )

                    def _apply_projection(
                        proj_receipt: OperationalFinalizationReceipt,
                        alias: str,
                        *,
                        _sp: str = signed_path,
                        _sb: bytes = signed_bytes,
                        _prov: str = provider,
                    ) -> None:
                        project_erp_signed_document_atomic(
                            schema=resolved_schema,
                            receipt=proj_receipt,
                            actor=actor,
                            signed_document_storage_path=_sp,
                            signed_pdf_bytes=_sb,
                            signature_provider=_prov,
                            using=alias,
                        )
                        outbox_table = f'"{resolved_schema}"."titansign_finalization_outbox"'
                        with connections[alias].cursor() as cursor:
                            cursor.execute(
                                f"SELECT state FROM {outbox_table} WHERE event_id = %s",
                                [proj_receipt.outbox_event_id],
                            )
                            row = cursor.fetchone()
                        if row is not None and row[0] == "pending":
                            _mark_outbox_delivered_in_tx(
                                schema=resolved_schema,
                                event_id=proj_receipt.outbox_event_id,
                                using=alias,
                            )

                    updated = replay_unprojected_receipt_pg(
                        schema=resolved_schema,
                        revision=op_rev,
                        binding=binding,
                        candidate=candidate,
                        signed_pdf_bytes=signed_bytes,
                        verify_signed_pdf=partial(_verify_replay_pdf_bytes, using=using),
                        apply_erp_projection=_apply_projection,
                        using=using,
                    )
                    if updated.projection_status is ProjectionStatus.PROJECTED:
                        projected += 1
        except Exception as exc:
            failed += 1
            _record_error(exc)

    return {
        "replayed_quarantined": replayed_quarantined,
        "projected": projected,
        "failed": failed,
        "scanned": len(unprojected),
        "error_codes": error_codes,
    }


class Command(BaseCommand):
    help = (
        "Consume durable TitanSign unprojected receipts and optionally replay quarantined events."
    )

    def add_arguments(self, parser):
        parser.add_argument("--actor-id", type=int, required=True, help="Active ERP actor PK.")
        parser.add_argument("--schema", default="", help="Override TITANSIGN_SCHEMA.")
        parser.add_argument("--limit", type=int, default=25, help="Max receipts to process.")
        parser.add_argument("--event-id", default="", help="Optional outbox_event_id UUID.")
        parser.add_argument(
            "--replay-quarantined",
            action="store_true",
            help="Explicitly replay a quarantined outbox event (requires --event-id).",
        )

    def handle(self, *args, **options):
        if getattr(settings, "TITANSIGN_ENABLED", False) is not True:
            raise CommandError("TITANSIGN_ENABLED is False; outbox consumption refused.")
        user_model = get_user_model()
        actor = user_model.objects.filter(pk=options["actor_id"], is_active=True).first()
        if actor is None:
            raise CommandError(f"Active ERP actor {options['actor_id']} not found.")
        if options["event_id"]:
            try:
                event_uuid = UUID(options["event_id"])
            except ValueError as exc:
                raise CommandError("Invalid --event-id UUID.") from exc
        else:
            event_uuid = None
        if options["replay_quarantined"] and event_uuid is None:
            raise CommandError("--replay-quarantined requires --event-id.")
        result = process_unprojected_titansign_receipts(
            actor=actor,
            schema=options["schema"] or None,
            limit=max(1, min(100, options["limit"])),
            event_id=event_uuid,
            replay_quarantined=bool(options["replay_quarantined"]),
        )
        self.stdout.write(json.dumps(result))
