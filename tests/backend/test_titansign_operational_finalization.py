"""Unit and forgery tests for TS-019/020 operational finalization & canonical manifest binding."""

from dataclasses import replace
from hashlib import sha256
from uuid import uuid4

import pytest

from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
    roles_evidence_fingerprint,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_finalization import (
    ProjectionStatus,
    consume_operational_outbox_projection_pg,
    operational_projection_schema_statements,
    verify_operational_finalization_binding,
)
from apps.signatures.operational_issuance import OperationalTarget
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import OutboxCandidate

ORIGINAL_PDF = b"%PDF-1.7\noperational-original-fixture\n%%EOF\n"
SIGNED_PDF = b"%PDF-1.7\noperational-signed-fixture\n%%EOF\n"


def _fixture(*, template_key="titan.delivery_note.v1", activity="titan", with_event=True):
    tenant_id = uuid4()
    dossier_id = uuid4()
    document_id = uuid4()
    revision_id = uuid4()
    request_id = uuid4()
    event_id = uuid4() if with_event else None
    application_id = uuid4()
    policy_sha256 = "b" * 64
    orig_sha = sha256(ORIGINAL_PDF).hexdigest()
    signed_sha = sha256(SIGNED_PDF).hexdigest()

    target = OperationalTarget(
        tenant_id=tenant_id,
        activity=activity,
        dossier_id=dossier_id,
        document_id=document_id,
        revision_id=revision_id,
        event_id=event_id,
    )
    revision = OperationalRevision(
        target=target,
        template_key=template_key,
        application_id=application_id,
        pdf_sha256=orig_sha,
        pdf_bytes=ORIGINAL_PDF,
    )
    role = ExpectedRoleEvidence(
        participant_id=uuid4(),
        role="client",
        evidence_id=uuid4(),
        manifest_sha256="c" * 64,
        key_ref="ergon-v1",
    )
    binding = FinalizationBinding(
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        policy_sha256=policy_sha256,
        final_sha256=signed_sha,
        roles=(role,),
    )
    manifest_sha = finalization_manifest(binding)
    candidate = OutboxCandidate(
        event_id=uuid4(),
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        final_sha256=signed_sha,
        manifest_sha256=manifest_sha,
    )
    return revision, binding, candidate


def _ok_verifier(orig_bytes, signed_bytes, revision, binding):
    assert orig_bytes == ORIGINAL_PDF
    assert signed_bytes == SIGNED_PDF
    assert revision.target.revision_id == binding.revision_id


def test_verified_receipt_binds_canonical_manifest_and_exact_roles():
    revision, binding, candidate = _fixture()
    receipt = verify_operational_finalization_binding(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=SIGNED_PDF,
        verify_signed_pdf=_ok_verifier,
    )

    assert receipt.manifest_sha256 == finalization_manifest(binding) == candidate.manifest_sha256
    assert receipt.roles == binding.roles
    assert receipt.roles_sha256 == roles_evidence_fingerprint(binding.roles)
    assert receipt.participant_ids == (binding.roles[0].participant_id,)
    assert receipt.projection_status is ProjectionStatus.UNPROJECTED
    assert receipt.projection_reason == "verification_only"


def test_ddl_statements_reject_invalid_schema_and_enforce_guards():
    ddl = operational_projection_schema_statements("ts_op_proj")
    assert len(ddl) == 6
    assert '"ts_op_proj"."titansign_operational_projection_receipt"' in ddl[0]
    assert "PRIMARY KEY (tenant_id, outbox_event_id)" in ddl[0]
    assert "BEFORE UPDATE OR DELETE" in ddl[2]
    assert "BEFORE TRUNCATE" in ddl[3]
    for bad_schema in ("", "public", "pg_catalog", "information_schema", "bad-schema", "A"):
        with pytest.raises(SignatureLifecycleError):
            operational_projection_schema_statements(bad_schema)


def test_pg_projection_requires_active_postgresql_transaction():
    revision, binding, candidate = _fixture()
    with pytest.raises(SignatureLifecycleError) as exc_info:
        consume_operational_outbox_projection_pg(
            schema="ts_op_proj",
            revision=revision,
            binding=binding,
            candidate=candidate,
            signed_pdf_bytes=SIGNED_PDF,
            verify_signed_pdf=_ok_verifier,
        )
    assert exc_info.value.code == "signature_transaction_required"


def test_handover_delivery_and_return_notes_require_event_id():
    for template_key, activity in (
        ("titan.delivery_note.v1", "titan"),
        ("hahitantsoa.delivery_note.v1", "hahitantsoa"),
        ("shared.return_note.v1", "titan"),
    ):
        revision, binding, candidate = _fixture(
            template_key=template_key, activity=activity, with_event=False
        )
        with pytest.raises(SignatureLifecycleError) as exc_info:
            verify_operational_finalization_binding(
                revision=revision,
                binding=binding,
                candidate=candidate,
                signed_pdf_bytes=SIGNED_PDF,
                verify_signed_pdf=_ok_verifier,
            )
        assert exc_info.value.code == "signature_operational_finalization_invalid"


def test_non_handover_document_rejects_spurious_event_id():
    revision, binding, candidate = _fixture(
        template_key="titan.proforma.v1", activity="titan", with_event=True
    )
    with pytest.raises(SignatureLifecycleError) as exc_info:
        verify_operational_finalization_binding(
            revision=revision,
            binding=binding,
            candidate=candidate,
            signed_pdf_bytes=SIGNED_PDF,
            verify_signed_pdf=_ok_verifier,
        )
    assert exc_info.value.code == "signature_operational_finalization_invalid"


@pytest.mark.parametrize(
    "mutation",
    [
        "cross_tenant",
        "cross_revision",
        "cross_request",
        "tampered_manifest_sha256",
        "tampered_role_evidence_id",
        "tampered_role_manifest",
        "tampered_role_participant",
        "tampered_policy_sha256",
        "same_original_and_signed",
        "corrupt_signed_envelope",
        "verifier_rejected",
        "exceeds_tenant_limit",
    ],
)
def test_fail_closed_manifest_forgery_and_integrity_checks(mutation):
    revision, binding, candidate = _fixture()
    signed_bytes = SIGNED_PDF
    verifier = _ok_verifier
    tenant_limit = None

    if mutation == "cross_tenant":
        candidate = replace(candidate, tenant_id=uuid4())
    elif mutation == "cross_revision":
        binding = replace(binding, revision_id=uuid4())
    elif mutation == "cross_request":
        candidate = replace(candidate, request_id=uuid4())
    elif mutation == "tampered_manifest_sha256":
        candidate = replace(candidate, manifest_sha256="f" * 64)
    elif mutation == "tampered_role_evidence_id":
        # Candidate keeps original manifest while binding role evidence_id is forged.
        forged_role = replace(binding.roles[0], evidence_id=uuid4())
        binding = replace(binding, roles=(forged_role,))
    elif mutation == "tampered_role_manifest":
        forged_role = replace(binding.roles[0], manifest_sha256="9" * 64)
        binding = replace(binding, roles=(forged_role,))
    elif mutation == "tampered_role_participant":
        forged_role = replace(binding.roles[0], participant_id=uuid4())
        binding = replace(binding, roles=(forged_role,))
    elif mutation == "tampered_policy_sha256":
        binding = replace(binding, policy_sha256="e" * 64)
    elif mutation == "same_original_and_signed":
        signed_bytes = ORIGINAL_PDF
        orig_sha = sha256(ORIGINAL_PDF).hexdigest()
        binding = replace(binding, final_sha256=orig_sha)
        candidate = replace(candidate, final_sha256=orig_sha)
    elif mutation == "corrupt_signed_envelope":
        signed_bytes = b"NOT-A-PDF-AT-ALL"
        bad_sha = sha256(signed_bytes).hexdigest()
        binding = replace(binding, final_sha256=bad_sha)
        candidate = replace(
            candidate, final_sha256=bad_sha, manifest_sha256=finalization_manifest(binding)
        )
    elif mutation == "verifier_rejected":

        def _reject(*_args):
            raise ValueError("cryptographic signature invalid")

        verifier = _reject
    elif mutation == "exceeds_tenant_limit":
        tenant_limit = len(ORIGINAL_PDF) - 1

    with pytest.raises(SignatureLifecycleError):
        verify_operational_finalization_binding(
            revision=revision,
            binding=binding,
            candidate=candidate,
            signed_pdf_bytes=signed_bytes,
            verify_signed_pdf=verifier,
            tenant_max_pdf_bytes=tenant_limit,
        )
