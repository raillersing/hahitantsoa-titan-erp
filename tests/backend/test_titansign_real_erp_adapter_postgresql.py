"""Real Django ORM integration tests for TitanSign ERP-SYNC adapter (Titan & Hahitantsoa).

Exercises `DjangoCommercialSignatureGateway` and `project_erp_signed_document_atomic`
against real Django ERP models (`User`, `Customer`, `ReservationDraft`,
`HahitantsoaEventDraft`, `DocumentInstance`, `AuditEvent`) and real
`apps.identity.authorization` permissions without modifying any ERP-SYNC file.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditEvent
from apps.customers.models import Customer
from apps.documents.models import DocumentInstance, DocumentInstanceStatus
from apps.hahitantsoa.models import HahitantsoaEventDraft
from apps.identity.models import ApplicationRole, UserRoleAssignment
from apps.identity.roles import CompanyRole
from apps.reservations.models import ReservationDraft
from apps.signatures.erp_sync_adapter import (
    DjangoCommercialSignatureGateway,
    project_erp_signed_document_atomic,
)
from apps.signatures.finalization_manifest import (
    ExpectedRoleEvidence,
    FinalizationBinding,
    finalization_manifest,
)
from apps.signatures.lifecycle import SignatureLifecycleError
from apps.signatures.operational_finalization import (
    OperationalFinalizationReceipt,
    ProjectionStatus,
)


class _InMemoryPrivatePDFStore:
    def __init__(self) -> None:
        self._files: dict[str, bytes] = {}

    def read_bytes(self, storage_path: str) -> bytes:
        if storage_path not in self._files:
            raise FileNotFoundError(storage_path)
        return self._files[storage_path]

    def write_immutable(self, storage_path: str, pdf_bytes: bytes) -> None:
        if storage_path in self._files:
            raise FileExistsError(storage_path)
        self._files[storage_path] = pdf_bytes


def _create_actor(username: str, role_slug: str):
    user_model = get_user_model()
    user = user_model.objects.create_user(username=username, password="UnusedTestPassword!123")
    role, _ = ApplicationRole.objects.get_or_create(
        slug=role_slug,
        defaults={"name": role_slug.replace("_", " ").title(), "is_active": True},
    )
    UserRoleAssignment.objects.create(user=user, role=role, is_active=True)
    return user


def _create_customer(code_suffix: str) -> Customer:
    return Customer.objects.create(
        party_type="individual",
        display_name=f"Client Ergon {code_suffix}",
        phone="+261340000001",
    )


def _create_document(
    *,
    customer: Customer,
    pdf_store: _InMemoryPrivatePDFStore,
    pdf_bytes: bytes,
    template_key: str,
    business_scope: str,
    document_type: str,
    reservation_draft: ReservationDraft | None = None,
    hahitantsoa_event_draft: HahitantsoaEventDraft | None = None,
    tamper_checksum: bool = False,
) -> DocumentInstance:
    path = f"private/documents/{uuid4()}.pdf"
    pdf_store.write_immutable(path, pdf_bytes)
    checksum = sha256(pdf_bytes).hexdigest()
    if tamper_checksum:
        checksum = ("0" if checksum[0] != "0" else "1") + checksum[1:]
    return DocumentInstance.objects.create(
        reservation_draft=reservation_draft,
        hahitantsoa_event_draft=hahitantsoa_event_draft,
        customer=customer,
        template_key=template_key,
        template_version="v1",
        template_label=f"Label {document_type}",
        business_scope=business_scope,
        document_type=document_type,
        template_status="active",
        template_source_kind="html",
        template_source_reference="source",
        template_path="tpl.html",
        template_preview_path="preview.html",
        template_validated_by_client=True,
        reservation_public_reference="REF-001",
        reservation_status="draft",
        customer_display_name=customer.display_name,
        status=DocumentInstanceStatus.ISSUED,
        pdf_storage_path=path,
        pdf_generated_at=timezone.now(),
        pdf_content_checksum=checksum,
        valid_until=timezone.now() + timedelta(days=7),
    )


@pytest.mark.django_db
def test_real_erp_orm_adapter_permissions_dec009_paper_scan_and_projection():
    manager = _create_actor("ts_manager_erp", CompanyRole.OWNER_MANAGER)
    reviewer = _create_actor("ts_reviewer_erp", CompanyRole.OWNER_MANAGER)
    unprivileged = _create_actor("ts_unpriv_erp", CompanyRole.CLEANER)

    customer = _create_customer("001")
    now = timezone.now()
    titan_draft = ReservationDraft.objects.create(
        customer=customer,
        start_at=now + timedelta(days=5),
        end_at=now + timedelta(days=7),
        subtotal_amount=Decimal("1000000.00"),
        total_amount=Decimal("1000000.00"),
        required_deposit_amount=Decimal("250000.00"),
    )
    hahi_draft = HahitantsoaEventDraft.objects.create(
        customer=customer,
        event_name="Mariage Ergon",
        start_at=now + timedelta(days=10),
        end_at=now + timedelta(days=11),
        space_rental_amount=Decimal("2000000.00"),
        total_amount=Decimal("2000000.00"),
        required_deposit_amount=Decimal("500000.00"),
    )

    store = _InMemoryPrivatePDFStore()
    orig_titan = b"%PDF-1.7\ntitan-real-orm-contract-v1\n%%EOF\n"
    signed_titan = b"%PDF-1.7\ntitan-real-orm-contract-v1-signed\n%%EOF\n"
    orig_hahi = b"%PDF-1.7\nhahi-real-orm-contract-v1\n%%EOF\n"
    signed_hahi = b"%PDF-1.7\nhahi-real-orm-contract-v1-signed\n%%EOF\n"

    proforma_doc = _create_document(
        customer=customer,
        pdf_store=store,
        pdf_bytes=b"%PDF-1.7\nproforma-never-sign\n%%EOF\n",
        template_key="titan.proforma.v1",
        business_scope="titan",
        document_type="proforma",
        reservation_draft=titan_draft,
    )
    tampered_doc = _create_document(
        customer=customer,
        pdf_store=store,
        pdf_bytes=orig_titan,
        template_key="titan.material_contract.v1",
        business_scope="titan",
        document_type="material_contract",
        reservation_draft=titan_draft,
        tamper_checksum=True,
    )
    titan_contract = _create_document(
        customer=customer,
        pdf_store=store,
        pdf_bytes=orig_titan,
        template_key="titan.material_contract.v1",
        business_scope="titan",
        document_type="material_contract",
        reservation_draft=titan_draft,
    )
    hahi_contract = _create_document(
        customer=customer,
        pdf_store=store,
        pdf_bytes=orig_hahi,
        template_key="hahitantsoa.contract.v1",
        business_scope="hahitantsoa",
        document_type="contract",
        hahitantsoa_event_draft=hahi_draft,
    )

    signed_titan_path = f"private/signed/{uuid4()}.pdf"
    store.write_immutable(signed_titan_path, signed_titan)
    tenant_id = uuid4()
    req_id_titan = uuid4()
    rev_id_titan = uuid4()

    gateway = DjangoCommercialSignatureGateway(
        schema="ts_real_orm_unused",
        tenant_id=tenant_id,
        pdf_store=store,
        resolve_signed_pdf_path=lambda rid: (
            titan_contract.pdf_storage_path,
            signed_titan_path,
            titan_contract.pdf_content_checksum,
            rev_id_titan,
        ),
    )

    # 1. Proforma MUST be refused for contract signing (DEC-009)
    with pytest.raises(SignatureLifecycleError, match="signature_operational_target_invalid"):
        gateway.issue_request(
            actor=manager,
            activity="titan",
            dossier_id=titan_draft.pk,
            document_id=proforma_doc.pk,
            revision_id=uuid4(),
            event_id=None,
        )

    # 2. Unprivileged role MUST be refused (403)
    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        gateway.issue_request(
            actor=unprivileged,
            activity="titan",
            dossier_id=titan_draft.pk,
            document_id=titan_contract.pk,
            revision_id=uuid4(),
            event_id=None,
        )

    # 3. Tampered stored PDF checksum mismatch MUST be refused fail-closed
    with pytest.raises(SignatureLifecycleError, match="signature_pdf_readback_invalid"):
        gateway.issue_request(
            actor=manager,
            activity="titan",
            dossier_id=titan_draft.pk,
            document_id=tampered_doc.pk,
            revision_id=uuid4(),
            event_id=None,
        )

    # 4. Real server-verified paper scan upload + distinct reviewer enforcement + AuditEvent
    uploaded = gateway.upload_paper_scan(
        actor=manager,
        request_id=req_id_titan,
        pdf_bytes=signed_titan,
        scan_sha256=sha256(signed_titan).hexdigest(),
        scan_size_bytes=len(signed_titan),
    )
    assert uploaded.status == "pending_review"
    assert uploaded.scan_sha256 == sha256(signed_titan).hexdigest()

    # Self-review MUST fail closed
    with pytest.raises(SignatureLifecycleError, match="signature_paper_scan_self_review_forbidden"):
        gateway.review_paper_scan(
            actor=manager,
            request_id=req_id_titan,
            scan_id=uploaded.scan_id,
            decision="approved",
            note="self review",
        )

    # Unprivileged reviewer MUST fail closed
    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        gateway.review_paper_scan(
            actor=unprivileged,
            request_id=req_id_titan,
            scan_id=uploaded.scan_id,
            decision="approved",
            note="unprivileged",
        )

    # Independent authorized reviewer succeeds and records real AuditEvent
    review_dto = gateway.review_paper_scan(
        actor=reviewer,
        request_id=req_id_titan,
        scan_id=uploaded.scan_id,
        decision="approved",
        note="Wet ink verified against original PDF",
    )
    assert review_dto.decision == "approved"
    assert AuditEvent.objects.filter(
        action="titansign.paper_scan_review_recorded", target_id=str(req_id_titan)
    ).exists()

    # 5. Real transactional ERP projection on BOTH Titan & Hahitantsoa ORM drafts (DEC-009 intact)
    for activity, draft, doc, orig_bytes, signed_bytes in (
        ("titan", titan_draft, titan_contract, orig_titan, signed_titan),
        ("hahitantsoa", hahi_draft, hahi_contract, orig_hahi, signed_hahi),
    ):
        req_id = uuid4()
        rev_id = uuid4()
        role = ExpectedRoleEvidence(
            participant_id=uuid4(),
            role="client",
            evidence_id=uuid4(),
            manifest_sha256="a" * 64,
            key_ref="ergon-v1",
        )
        binding = FinalizationBinding(
            tenant_id=tenant_id,
            request_id=req_id,
            revision_id=rev_id,
            original_sha256=sha256(orig_bytes).hexdigest(),
            policy_sha256="b" * 64,
            final_sha256=sha256(signed_bytes).hexdigest(),
            roles=(role,),
        )
        receipt = OperationalFinalizationReceipt(
            tenant_id=tenant_id,
            activity=activity,
            dossier_id=draft.pk,
            document_id=doc.pk,
            revision_id=rev_id,
            event_id=None,
            template_key=doc.template_key,
            application_id=None,
            request_id=req_id,
            policy_sha256=binding.policy_sha256,
            original_pdf_sha256=binding.original_sha256,
            signed_pdf_sha256=binding.final_sha256,
            manifest_sha256=finalization_manifest(binding),
            roles_sha256="c" * 64,
            roles=(role,),
            outbox_event_id=uuid4(),
            projection_status=ProjectionStatus.PROJECTED,
        )
        # Simulated crash rollback inside atomic block reverts BOTH contract_signed_at & AuditEvent
        with pytest.raises(RuntimeError), transaction.atomic():
            project_erp_signed_document_atomic(receipt=receipt, actor=manager)
            raise RuntimeError("simulated crash after ERP projection")
        draft.refresh_from_db()
        assert draft.contract_signed_at is None
        assert not AuditEvent.objects.filter(
            action="titansign.operational_document_projected", target_id=str(doc.pk)
        ).exists()

        # Clean atomic commit stamps contract_signed_at + contract_signed_by WITHOUT confirming!
        with transaction.atomic():
            project_erp_signed_document_atomic(receipt=receipt, actor=manager)
        draft.refresh_from_db()
        assert draft.contract_signed_at is not None
        assert draft.contract_signed_by_id == manager.pk
        assert draft.status == "draft", (
            "DEC-009: contract signature must NOT confirm before deposit"
        )
        assert draft.confirmed_at is None
        assert AuditEvent.objects.filter(
            action="titansign.operational_document_projected", target_id=str(doc.pk)
        ).exists()

    # 6. Authorized private PDF download vs unauthorized refusal
    with pytest.raises(SignatureLifecycleError, match="signature_employee_access_denied"):
        gateway.read_authorized_pdf(actor=unprivileged, request_id=req_id_titan, kind="signed")
    orig_dl = gateway.read_authorized_pdf(actor=manager, request_id=req_id_titan, kind="original")
    signed_dl = gateway.read_authorized_pdf(actor=manager, request_id=req_id_titan, kind="signed")
    assert orig_dl.pdf_bytes == orig_titan
    assert signed_dl.pdf_bytes == signed_titan
