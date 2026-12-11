"""Tests for TS-019/020 operational finalization verification and idempotent outbox consumption."""

from dataclasses import dataclass, replace
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
    consume_operational_outbox_projection,
    verify_operational_finalization_binding,
)
from apps.signatures.operational_issuance import OperationalTarget
from apps.signatures.operational_revision_store import OperationalRevision
from apps.signatures.outbox_store import OutboxCandidate


@dataclass(frozen=True, slots=True)
class _RoleEvidenceFixture:
    participant_id: UUID
    role: str
    evidence_id: UUID
    manifest_sha256: str
    key_ref: str


@dataclass(frozen=True, slots=True)
class _FinalizationBindingFixture:
    tenant_id: UUID
    request_id: UUID
    revision_id: UUID
    original_sha256: str
    policy_sha256: str
    final_sha256: str
    roles: tuple[_RoleEvidenceFixture, ...]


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
    role = _RoleEvidenceFixture(
        participant_id=uuid4(),
        role="client",
        evidence_id=uuid4(),
        manifest_sha256="c" * 64,
        key_ref="ergon-v1",
    )
    binding = _FinalizationBindingFixture(
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        policy_sha256=policy_sha256,
        final_sha256=signed_sha,
        roles=(role,),
    )
    candidate = OutboxCandidate(
        event_id=uuid4(),
        tenant_id=tenant_id,
        request_id=request_id,
        revision_id=revision_id,
        original_sha256=orig_sha,
        final_sha256=signed_sha,
        manifest_sha256="d" * 64,
    )
    return revision, binding, candidate


def _ok_verifier(orig_bytes, signed_bytes, revision, binding):
    assert orig_bytes == ORIGINAL_PDF
    assert signed_bytes == SIGNED_PDF
    assert revision.target.revision_id == binding.revision_id


def test_unprojected_when_no_erp_adapter_available():
    revision, binding, candidate = _fixture()
    store: dict[tuple, OperationalFinalizationReceipt] = {}

    receipt = consume_operational_outbox_projection(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=SIGNED_PDF,
        verify_signed_pdf=_ok_verifier,
        load_existing_receipt=lambda t, e: store.get((t, e)),
        save_receipt=lambda r: store.__setitem__((r.tenant_id, r.outbox_event_id), r),
        apply_erp_projection=None,
    )

    assert receipt.projection_status is ProjectionStatus.UNPROJECTED
    assert receipt.projection_reason == "erp_projection_adapter_unavailable"
    assert receipt.tenant_id == revision.target.tenant_id
    assert receipt.dossier_id == revision.target.dossier_id
    assert receipt.document_id == revision.target.document_id
    assert receipt.event_id == revision.target.event_id
    assert receipt.signed_pdf_sha256 == sha256(SIGNED_PDF).hexdigest()


def test_idempotent_projection_runs_once_and_upgrades_from_unprojected():
    revision, binding, candidate = _fixture()
    store: dict[tuple, OperationalFinalizationReceipt] = {}
    calls: list[OperationalFinalizationReceipt] = []

    # First pass without adapter leaves explicit UNPROJECTED receipt.
    first = consume_operational_outbox_projection(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=SIGNED_PDF,
        verify_signed_pdf=_ok_verifier,
        load_existing_receipt=lambda t, e: store.get((t, e)),
        save_receipt=lambda r: store.__setitem__((r.tenant_id, r.outbox_event_id), r),
        apply_erp_projection=None,
    )
    assert first.projection_status is ProjectionStatus.UNPROJECTED
    assert len(calls) == 0

    # Once adapter is mounted, consuming the same candidate projects once.
    second = consume_operational_outbox_projection(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=SIGNED_PDF,
        verify_signed_pdf=_ok_verifier,
        load_existing_receipt=lambda t, e: store.get((t, e)),
        save_receipt=lambda r: store.__setitem__((r.tenant_id, r.outbox_event_id), r),
        apply_erp_projection=calls.append,
    )
    assert second.projection_status is ProjectionStatus.PROJECTED
    assert second.projection_reason is None
    assert len(calls) == 1

    # Replaying the exact same outbox event is idempotent and does NOT re-invoke ERP projection.
    third = consume_operational_outbox_projection(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=SIGNED_PDF,
        verify_signed_pdf=_ok_verifier,
        load_existing_receipt=lambda t, e: store.get((t, e)),
        save_receipt=lambda r: store.__setitem__((r.tenant_id, r.outbox_event_id), r),
        apply_erp_projection=calls.append,
    )
    assert third == second
    assert len(calls) == 1


def test_conflicting_replay_on_same_outbox_event_raises_conflict():
    revision, binding, candidate = _fixture()
    store: dict[tuple, OperationalFinalizationReceipt] = {}
    consume_operational_outbox_projection(
        revision=revision,
        binding=binding,
        candidate=candidate,
        signed_pdf_bytes=SIGNED_PDF,
        verify_signed_pdf=_ok_verifier,
        load_existing_receipt=lambda t, e: store.get((t, e)),
        save_receipt=lambda r: store.__setitem__((r.tenant_id, r.outbox_event_id), r),
        apply_erp_projection=lambda _: None,
    )

    alt_signed = b"%PDF-1.7\noperational-signed-different\n%%EOF\n"
    alt_sha = sha256(alt_signed).hexdigest()
    alt_binding = replace(binding, final_sha256=alt_sha)
    alt_candidate = replace(candidate, final_sha256=alt_sha)

    with pytest.raises(SignatureLifecycleError) as exc_info:
        consume_operational_outbox_projection(
            revision=revision,
            binding=alt_binding,
            candidate=alt_candidate,
            signed_pdf_bytes=alt_signed,
            verify_signed_pdf=lambda *_args: None,
            load_existing_receipt=lambda t, e: store.get((t, e)),
            save_receipt=lambda r: store.__setitem__((r.tenant_id, r.outbox_event_id), r),
            apply_erp_projection=lambda _: None,
        )
    assert exc_info.value.code == "signature_operational_finalization_conflict"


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
        "same_original_and_signed",
        "corrupt_signed_envelope",
        "verifier_rejected",
        "exceeds_tenant_limit",
    ],
)
def test_fail_closed_security_and_integrity_checks(mutation):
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
    elif mutation == "same_original_and_signed":
        signed_bytes = ORIGINAL_PDF
        orig_sha = sha256(ORIGINAL_PDF).hexdigest()
        binding = replace(binding, final_sha256=orig_sha)
        candidate = replace(candidate, final_sha256=orig_sha)
    elif mutation == "corrupt_signed_envelope":
        signed_bytes = b"NOT-A-PDF-AT-ALL"
        bad_sha = sha256(signed_bytes).hexdigest()
        binding = replace(binding, final_sha256=bad_sha)
        candidate = replace(candidate, final_sha256=bad_sha)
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
