"""Server-only paper seal bridge, called inside existing PostgreSQL transactions."""

from __future__ import annotations

from dataclasses import dataclass
from hmac import compare_digest

from django.conf import settings
from django.db import connections

from apps.signatures.config import is_pades_seal_required
from apps.signatures.finalization_manifest import finalization_manifest, roles_evidence_fingerprint
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.paper_finalization_binding import (
    build_paper_finalization_binding,
    paper_review_outbox_event_id,
)
from apps.signatures.paper_sealed_artifact import (
    final_paper_storage_path,
    require_paper_seal_policy,
    verify_organizational_paper_seal,
    verify_paper_artifact_pair,
    write_verified_immutable,
)
from apps.signatures.policy_repository import load_request_policy
from apps.signatures.trust.pades_signer import seal_pdf_pades_bb
from apps.signatures.trust.signer_provider import (
    build_runtime_pdf_signer_provider,
    load_runtime_trust_roots_pem,
)


@dataclass(frozen=True, slots=True)
class PaperArtifact:
    raw: bytes
    digest: str
    path: str
    seal_metadata: dict[str, object] | None


def prepare_reviewed_paper_artifact(
    *, tenant_id, request_id, revision_id, finalized, raw, store, using
):
    """Seal only after independent review; freeze exact final bytes before Outbox."""
    policy, _ = load_request_policy(tenant_id=tenant_id, request_id=request_id, using=using)
    required = require_paper_seal_policy(policy, runtime_required=is_pades_seal_required())
    verify_paper_artifact_pair(
        scan_bytes=raw,
        final_bytes=raw,
        scan_sha256=finalized.scan_sha256,
        final_sha256=finalized.scan_sha256,
        scan_size_bytes=finalized.scan_size_bytes,
        require_seal=False,
    )
    if not required:
        return PaperArtifact(raw, finalized.scan_sha256, finalized.storage_path, None)
    if getattr(settings, "TITANSIGN_PAPER_PADES_ENABLED", False) is not True:
        raise SignatureLifecycleError("signature_pades_paper_not_qualified")
    signer = build_runtime_pdf_signer_provider()
    if signer is None:
        raise SignatureLifecycleError("signature_pades_signer_unavailable")
    result = seal_pdf_pades_bb(raw, signer_provider=signer, tenant_id=str(tenant_id))
    final = result.signed_pdf_bytes
    digest = result.signed_pdf_sha256
    roots = signer.trust_roots_for_tenant(tenant_id=str(tenant_id))
    verify_paper_artifact_pair(
        scan_bytes=raw,
        final_bytes=final,
        scan_sha256=finalized.scan_sha256,
        final_sha256=digest,
        scan_size_bytes=finalized.scan_size_bytes,
        require_seal=True,
        verify_seal=lambda scan, signed: verify_organizational_paper_seal(
            scan, signed, trust_roots_pem=roots, expected_cert_sha256=result.metadata.cert_sha256
        ),
    )
    path = final_paper_storage_path(
        tenant_id=tenant_id, revision_id=revision_id, request_id=request_id, final_sha256=digest
    )
    write_verified_immutable(store, path=path, raw=final)
    return PaperArtifact(
        final,
        digest,
        path,
        {
            "profile": "PAdES-B-B",
            "seal_scope": result.metadata.seal_scope,
            "provider_kind": result.metadata.provider_kind,
            "field_name": result.field_name,
            "org_name": result.metadata.org_name,
            "cert_subject": result.metadata.cert_subject,
            "cert_issuer": result.metadata.cert_issuer,
            "cert_serial_hex": result.metadata.cert_serial_hex,
            "cert_sha256": result.metadata.cert_sha256,
            "is_test_pki": result.metadata.is_test_pki,
            "is_self_signed": result.metadata.is_self_signed,
        },
    )


def read_verified_paper_pair(
    *, tenant_id, request_id, revision_id, scan_path, scan_sha, scan_size, final_sha, store, using
):
    """Read both private artifacts; never use a mutable flag to reinterpret old receipts."""
    expected_path = f"titansign/paper_scans/{tenant_id}/{request_id}/{scan_sha}.pdf"
    if scan_path != expected_path:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    policy, _ = load_request_policy(tenant_id=tenant_id, request_id=request_id, using=using)
    required = require_paper_seal_policy(policy, runtime_required=False)
    path = (
        scan_path
        if scan_sha == final_sha
        else final_paper_storage_path(
            tenant_id=tenant_id,
            revision_id=revision_id,
            request_id=request_id,
            final_sha256=final_sha,
        )
    )
    try:
        scan = store.read_bytes(scan_path)
        final = scan if path == scan_path else store.read_bytes(path)
    except Exception:
        raise SignatureLifecycleError("signature_pdf_readback_invalid") from None

    def verify(scan_bytes, final_bytes):
        roots = load_runtime_trust_roots_pem()
        if not roots:
            raise SignatureLifecycleError("signature_pades_trust_roots_required")
        verify_organizational_paper_seal(scan_bytes, final_bytes, trust_roots_pem=roots)

    verify_paper_artifact_pair(
        scan_bytes=scan,
        final_bytes=final,
        scan_sha256=scan_sha,
        final_sha256=final_sha,
        scan_size_bytes=scan_size,
        require_seal=required,
        verify_seal=verify,
    )
    return scan, final, path


def verify_paper_projection(*, schema, receipt, signed_pdf_bytes, store, using):
    """Reconstruct the manifest from the approved row, and bind exact event + bytes.

    This function does not authorize the actor or mutate business state. Its caller
    already holds the ERP locks and checks the immutable receipt and provenance.
    """
    import re

    if not isinstance(schema, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
        raise SignatureLifecycleError("signature_operational_finalization_conflict")
    db = connections[using]
    if db.vendor != "postgresql" or not db.in_atomic_block:
        raise SignatureLifecycleError("signature_transaction_required")
    from apps.signatures.models import SignatureParticipant, SignatureRequest

    req = (
        SignatureRequest.objects.using(using)
        .filter(pk=receipt.request_id, tenant_id=receipt.tenant_id, revision_id=receipt.revision_id)
        .first()
    )
    if (
        req is None
        or req.document_sha256 != receipt.original_pdf_sha256
        or req.policy_sha256 != receipt.policy_sha256
    ):
        raise SignatureLifecycleError("signature_operational_finalization_conflict")
    with db.cursor() as cursor:
        cursor.execute(
            f'''SELECT review_id, storage_path, scan_sha256, scan_size_bytes
            FROM "{schema}"."titansign_paper_scan_submission"
            WHERE tenant_id = %s AND request_id = %s AND revision_id = %s
            AND document_id = %s AND dossier_id = %s AND activity = %s
            AND review_status = 'approved' LIMIT 2''',
            [
                receipt.tenant_id,
                receipt.request_id,
                receipt.revision_id,
                receipt.document_id,
                receipt.dossier_id,
                receipt.activity,
            ],
        )
        rows = cursor.fetchall()
    if len(rows) != 1:
        raise SignatureLifecycleError("signature_operational_finalization_conflict")
    review_id, scan_path, scan_sha, scan_size = rows[0]
    participants = tuple(
        SignatureParticipant.objects.using(using)
        .filter(request=req)
        .order_by("position")
        .values_list("pk", "role")
    )
    binding = build_paper_finalization_binding(
        tenant_id=receipt.tenant_id,
        request_id=receipt.request_id,
        revision_id=receipt.revision_id,
        original_sha256=receipt.original_pdf_sha256,
        policy_sha256=receipt.policy_sha256,
        review_id=review_id,
        scan_sha256=scan_sha,
        final_sha256=receipt.signed_pdf_sha256,
        participants=participants,
    )
    if (
        paper_review_outbox_event_id(
            tenant_id=receipt.tenant_id, request_id=receipt.request_id, review_id=review_id
        )
        != receipt.outbox_event_id
        or not compare_digest(finalization_manifest(binding), receipt.manifest_sha256)
        or not compare_digest(roles_evidence_fingerprint(binding.roles), receipt.roles_sha256)
    ):
        raise SignatureLifecycleError("signature_operational_finalization_conflict")
    scan, final, path = read_verified_paper_pair(
        tenant_id=receipt.tenant_id,
        request_id=receipt.request_id,
        revision_id=receipt.revision_id,
        scan_path=scan_path,
        scan_sha=scan_sha,
        scan_size=scan_size,
        final_sha=receipt.signed_pdf_sha256,
        store=store,
        using=using,
    )
    if type(signed_pdf_bytes) is not bytes or signed_pdf_bytes != final:
        raise SignatureLifecycleError("signature_pdf_readback_invalid")
    return scan, scan_sha, path
